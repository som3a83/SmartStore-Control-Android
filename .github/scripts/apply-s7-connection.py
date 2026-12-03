from pathlib import Path
import re

root = Path("appsrc")
def put(rel, content):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content.strip() + "\n", encoding="utf-8")

put("src/core/transport/native.ts", r"""
import { Capacitor, registerPlugin } from "@capacitor/core";
type NativeTransport = {
  tcpOpen(options: { host: string; port: number; timeoutMs: number }): Promise<{ connected: boolean; host: string; port: number }>;
  tcpSend(options: { data: string }): Promise<void>;
  tcpReceive(options: { timeoutMs: number }): Promise<{ data: string }>;
  tcpClose(): Promise<void>;
  wifiInfo(): Promise<{ wifiConnected: boolean; ssid: string; network: string; rssi: number; frequency: number }>;
  openWifiSettings(): Promise<void>;
};
const nativePlugin = registerPlugin<NativeTransport>("SmartTransport");
function plugin(): NativeTransport {
  if (!Capacitor.isNativePlatform()) throw new Error("الاتصال الحقيقي متاح داخل APK فقط؛ المتصفح للمحاكاة.");
  return nativePlugin;
}
const toBase64 = (bytes: Uint8Array) => {
  let binary = "";
  bytes.forEach((b) => binary += String.fromCharCode(b));
  return btoa(binary);
};
const fromBase64 = (value: string) => Uint8Array.from(atob(value), c => c.charCodeAt(0));
export const SmartTransport = {
  isNative: () => Capacitor.isNativePlatform(),
  tcpOpen: (host: string, port: number, timeoutMs = 3000) => plugin().tcpOpen({ host, port, timeoutMs }),
  tcpSend: (data: Uint8Array) => plugin().tcpSend({ data: toBase64(data) }),
  async tcpReceive(timeoutMs = 3000) { const result = await plugin().tcpReceive({ timeoutMs }); return fromBase64(result.data); },
  tcpClose: () => plugin().tcpClose(),
  wifiInfo: () => plugin().wifiInfo(),
  openWifiSettings: () => plugin().openWifiSettings()
};
""")

put("src/core/drivers/s7.ts", r"""
/** Siemens S7 ISO-on-TCP read-only session primitives. */
export const driverVersion = "1.1.0";
export const capabilities = { read: true, write: false, protocols: ["s7"] } as const;
function tpkt(payload: number[]): Uint8Array {
  const length = payload.length + 4;
  return new Uint8Array([0x03, 0x00, (length >> 8) & 0xff, length & 0xff, ...payload]);
}
export function buildCotpConnect(rack = 0, slot = 1): Uint8Array {
  if (!Number.isInteger(rack) || rack < 0 || rack > 7) throw new Error("Rack must be 0..7");
  if (!Number.isInteger(slot) || slot < 0 || slot > 31) throw new Error("Slot must be 0..31");
  const dstTsap = 0x0100 | (rack * 0x20 + slot);
  return tpkt([0x11,0xe0,0,0,0,1,0,0xc0,1,0x0a,0xc1,2,1,0,0xc2,2,(dstTsap>>8)&255,dstTsap&255]);
}
export function buildS7SetupCommunication(): Uint8Array {
  return tpkt([0x02,0xf0,0x80,0x32,0x01,0,0,0,0,0,8,0,0,0xf0,0,0,1,0,1,1,0xe0]);
}
export function validateTpkt(frame: Uint8Array): void {
  if (frame.length < 7 || frame[0] !== 3 || frame[1] !== 0) throw new Error("Invalid TPKT response");
  const length = (frame[2] << 8) | frame[3];
  if (length !== frame.length) throw new Error("Incomplete TPKT frame ("+frame.length+"/"+length+")");
}
export function validateCotpConfirm(frame: Uint8Array): void {
  validateTpkt(frame);
  if (frame[5] !== 0xd0) throw new Error("PLC rejected COTP connection request");
}
export function validateS7SetupResponse(frame: Uint8Array): { pduLength: number } {
  validateTpkt(frame);
  const s7 = frame.findIndex((v,i) => i+1 < frame.length && v === 0x32 && frame[i+1] === 0x03);
  if (s7 < 0 || frame.length < s7+20) throw new Error("Invalid S7 Setup Communication response");
  const errorClass=frame[s7+10], errorCode=frame[s7+11];
  if (errorClass !== 0 || errorCode !== 0) throw new Error("S7 setup rejected ("+errorClass+":"+errorCode+")");
  return { pduLength: (frame[s7+18] << 8) | frame[s7+19] };
}
export function buildS7Read(db:number, byteOffset:number, length:number, rack=0, slot=1): Uint8Array {
  if (!Number.isInteger(db) || db<0 || db>65535) throw new Error("Invalid DB number");
  if (!Number.isInteger(byteOffset) || byteOffset<0 || byteOffset>0x1fffff) throw new Error("Invalid DB offset");
  if (!Number.isInteger(length) || length<1 || length>200) throw new Error("Invalid read length");
  void rack; void slot;
  const bitAddress=byteOffset*8;
  const param=[0x04,0x01,0x12,0x0a,0x10,0x02,(length>>8)&255,length&255,0x84,(db>>8)&255,db&255,(bitAddress>>16)&255,(bitAddress>>8)&255,bitAddress&255];
  const payload=[0x02,0xf0,0x80,0x32,0x01,0,0,0,1,0,14,0,0,...param];
  const total=payload.length+4;
  payload.splice(0,0,3,0,(total>>8)&255,total&255);
  return new Uint8Array(payload);
}
export function s7WriteBlocked(): never {
  throw Object.assign(new Error("PLC writes are disabled in this monitoring build"), {code:"blocked"});
}
""")

put("src/core/drivers/s7-session.ts", r"""
import { buildCotpConnect, buildS7SetupCommunication, validateCotpConfirm, validateS7SetupResponse } from "./s7";
import { SmartTransport } from "../transport/native";
/** Performs a real ISO-on-TCP + S7 Setup Communication handshake. PLC writes are not supported. */
export async function openS7Session(host:string,port=102,rack=0,slot=1,timeoutMs=3000) {
  if (!host.trim()) throw new Error("أدخل عنوان IP الخاص بالشاتل");
  await SmartTransport.tcpOpen(host.trim(),port,timeoutMs);
  try {
    await SmartTransport.tcpSend(buildCotpConnect(rack,slot));
    validateCotpConfirm(await SmartTransport.tcpReceive(timeoutMs));
    await SmartTransport.tcpSend(buildS7SetupCommunication());
    const negotiated=validateS7SetupResponse(await SmartTransport.tcpReceive(timeoutMs));
    return {host:host.trim(),port,rack,slot,pduLength:negotiated.pduLength,protocol:"Siemens S7 ISO-on-TCP"};
  } catch (error) {
    await SmartTransport.tcpClose().catch(()=>undefined);
    throw error;
  }
}
""")

put("android/app/src/main/java/com/smartstore/control/SmartTransport.java", r"""
package com.smartstore.control;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.annotation.CapacitorPlugin;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.JSObject;
import android.content.Context;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.wifi.WifiInfo;
import android.net.wifi.WifiManager;
import android.os.Build;
import android.util.Base64;
import java.io.*;
import java.net.*;
import java.util.concurrent.*;
@CapacitorPlugin(name="SmartTransport")
public class SmartTransport extends Plugin {
  private volatile Socket socket;
  private volatile OutputStream out;
  private volatile InputStream in;
  private final ExecutorService bg=Executors.newSingleThreadExecutor();
  @PluginMethod public void tcpOpen(PluginCall call) {
    String host=call.getString("host"); Integer port=call.getInt("port",102); Integer timeout=call.getInt("timeoutMs",3000);
    if(host==null||host.trim().isEmpty()){call.reject("hostname is required");return;}
    if(port==null||port<1||port>65535){call.reject("invalid TCP port");return;}
    bg.submit(()->{try{closeSocket();Socket next=new Socket();next.connect(new InetSocketAddress(host.trim(),port),timeout==null?3000:timeout);next.setSoTimeout(timeout==null?3000:timeout);socket=next;out=next.getOutputStream();in=next.getInputStream();JSObject r=new JSObject();r.put("connected",true);r.put("host",host.trim());r.put("port",port);call.resolve(r);}catch(Exception e){closeSocket();call.reject("TCP connect failed: "+e.getMessage());}});
  }
  @PluginMethod public void tcpSend(PluginCall call) {
    String data=call.getString("data");if(data==null){call.reject("data is required");return;}
    bg.submit(()->{try{if(out==null||socket==null||socket.isClosed())throw new IOException("TCP socket is not open");out.write(Base64.decode(data,Base64.DEFAULT));out.flush();call.resolve();}catch(Exception e){call.reject(e.getMessage());}});
  }
  @PluginMethod public void tcpReceive(PluginCall call) {
    Integer timeout=call.getInt("timeoutMs",3000);
    bg.submit(()->{try{Socket active=socket;InputStream stream=in;if(active==null||active.isClosed()||stream==null)throw new IOException("TCP socket is not open");active.setSoTimeout(timeout==null?3000:timeout);byte[] h=readFully(stream,4);if((h[0]&255)!=3||h[1]!=0)throw new IOException("Invalid TPKT header");int len=((h[2]&255)<<8)|(h[3]&255);if(len<7||len>8192)throw new IOException("Invalid TPKT length: "+len);byte[] body=readFully(stream,len-4);byte[] frame=new byte[len];System.arraycopy(h,0,frame,0,4);System.arraycopy(body,0,frame,4,body.length);JSObject r=new JSObject();r.put("data",Base64.encodeToString(frame,Base64.NO_WRAP));call.resolve(r);}catch(Exception e){call.reject("TCP receive failed: "+e.getMessage());}});
  }
  private byte[] readFully(InputStream stream,int length)throws IOException{byte[] b=new byte[length];int off=0;while(off<length){int n=stream.read(b,off,length-off);if(n<0)throw new EOFException("PLC closed the connection");off+=n;}return b;}
  private void closeSocket(){try{if(socket!=null)socket.close();}catch(Exception ignored){}socket=null;in=null;out=null;}
  @PluginMethod public void tcpClose(PluginCall call){bg.submit(()->{closeSocket();call.resolve();});}
  @PluginMethod public void openWifiSettings(PluginCall call){try{getActivity().startActivity(new android.content.Intent(android.provider.Settings.ACTION_WIFI_SETTINGS));call.resolve();}catch(Exception e){call.reject(e.getMessage());}}
  @PluginMethod public void wifiInfo(PluginCall call){
    try{
      ConnectivityManager cm=(ConnectivityManager)getContext().getSystemService(Context.CONNECTIVITY_SERVICE);
      Network wifiNetwork=null;NetworkCapabilities caps=null;
      if(cm!=null){for(Network n:cm.getAllNetworks()){NetworkCapabilities c=cm.getNetworkCapabilities(n);if(c!=null&&c.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)){wifiNetwork=n;caps=c;break;}}cm.bindProcessToNetwork(wifiNetwork);}
      boolean connected=wifiNetwork!=null;String ssid="";int rssi=-127,frequency=0;
      if(connected&&caps!=null){
        if(Build.VERSION.SDK_INT>=31){Object info=caps.getTransportInfo();if(info instanceof WifiInfo){WifiInfo w=(WifiInfo)info;ssid=w.getSSID();rssi=w.getRssi();frequency=w.getFrequency();}}
        if(ssid==null||ssid.equals("<unknown ssid>")){WifiManager wm=(WifiManager)getContext().getApplicationContext().getSystemService(Context.WIFI_SERVICE);if(wm!=null&&wm.getConnectionInfo()!=null){ssid=wm.getConnectionInfo().getSSID();rssi=wm.getConnectionInfo().getRssi();frequency=wm.getConnectionInfo().getFrequency();}}
      }
      JSObject r=new JSObject();r.put("wifiConnected",connected);r.put("ssid",ssid==null?"":ssid.replace("\"",""));r.put("rssi",rssi);r.put("frequency",frequency);r.put("network",connected?"WIFI_BOUND_FOR_LOCAL_PLC":"OTHER_OR_NONE");call.resolve(r);
    }catch(Exception e){call.reject("Wi-Fi state error: "+e.getMessage());}
  }
  @PluginMethod public void serialList(PluginCall call){call.resolve(new JSObject().put("devices","[]"));}
  @PluginMethod public void serialOpen(PluginCall call){call.reject("USB serial is not implemented");}
  @PluginMethod public void btClassicList(PluginCall call){call.resolve(new JSObject().put("devices","[]"));}
  @PluginMethod public void btClassicConnect(PluginCall call){call.reject("Bluetooth SPP is not implemented");}
  @PluginMethod public void getVersion(PluginCall call){call.resolve(new JSObject().put("version","1.1.0"));}
  @Override protected void handleOnDestroy(){closeSocket();bg.shutdownNow();super.handleOnDestroy();}
}
""")

app = root / "src/App.tsx"
s = app.read_text(encoding="utf-8")
if 'import { openS7Session }' not in s:\n    s = s.replace('import { SimulatorDriver } from "./core/drivers/simulator";', 'import { SimulatorDriver } from "./core/drivers/simulator";\nimport { openS7Session } from "./core/drivers/s7-session";\nimport { SmartTransport } from "./core/transport/native";')
s = s.replace('const [connHost,setConnHost]=useState("192.168.10.11"); const [connPort,setConnPort]=useState("502");',
'''const [connHost,setConnHost]=useState("192.168.0.254"); const [connPort,setConnPort]=useState("102");
  const [rack,setRack]=useState("0"); const [slot,setSlot]=useState("1");
  const [wifiStatus,setWifiStatus]=useState<{wifiConnected:boolean;ssid:string;network:string;rssi:number;frequency:number}|null>(null);
  const [realLinkOk,setRealLinkOk]=useState(false);
  const [linkMsg,setLinkMsg]=useState("غير متصل — في انتظار شبكة الشاتل");
  const [liveValues,setLiveValues]=useState<Record<string,Record<string,any>>>({});''')
s = s.replace('''for(const f of fleet){ const vv=drivers.current[f.id].tick();''','''for(const f of fleet){ const vv=(realLinkOk && f.id===sel) ? {} : drivers.current[f.id].tick();''')
s = s.replace('''setHistory(h=>[...h.slice(-40), {t:h[h.length-1].t+1, soc: Math.round((next[sel]?.["battery.soc"]||78)*10)/10 , v:48.2}]); },900); return ()=>clearInterval(iv); },[user, sel, fleet]);''',
'''if(!realLinkOk) setHistory(h=>[...h.slice(-40), {t:h[h.length-1].t+1, soc: Math.round((next[sel]?.["battery.soc"]||78)*10)/10 , v:48.2}]); },900); return ()=>clearInterval(iv); },[user, sel, fleet, realLinkOk, scenarioOn, scenario]);''')
s = s.replace('''  const v = values[sel]||drivers.current[sel]?.values||{};
  const battery = v["battery.soc"] ?? null; const speed=v["travel.speed"]??null; const pos=v["travel.position"]??null;
  const [realLinkOk,setRealLinkOk]=useState(false); const [linkMsg,setLinkMsg]=useState("محاكاة — غير متصل بعتاد حقيقي"); const linkOk=realLinkOk;''',
'''  const linkOk=realLinkOk;
  const v = linkOk ? (liveValues[sel]||{}) : (values[sel]||drivers.current[sel]?.values||{});
  const battery = v["battery.soc"] ?? null; const speed=v["travel.speed"]??null; const pos=v["travel.position"]??null;''')
s = s.replace('''<select value={sel} onChange={e=>setSel(e.target.value)} className="p-2 rounded-xl border bg-transparent font-bold">''',
'''<select value={sel} onChange={async e=>{if(linkOk){await SmartTransport.tcpClose().catch(()=>undefined);setRealLinkOk(false);setLinkMsg("تم فصل الشاتل السابق");}setSel(e.target.value);}} className="p-2 rounded-xl border bg-transparent font-bold">''')
s = s.replace('طوارئ: جاهز</span>', '{linkOk?"الطوارئ: غير مقاس":"طوارئ: جاهز (محاكاة)"}</span>')
s = s.replace('تنبيه {(v["warning"]?1:0)}', 'تنبيه {linkOk?"غير مقاس":(v["warning"]?1:0)}')
s = s.replace('الوضع: {mode==="AUTO"?"AUTO":"MANUAL"}', 'الوضع: {linkOk?"غير مقاس":(mode==="AUTO"?"AUTO":"MANUAL")}')
s = s.replace('{battery===null?"غير مقاس":Math.round(battery)+"%"} <Badge t="SIMULATED"/>', '{battery===null?"غير مقاس":Math.round(battery)+"%"} <Badge t={linkOk?"NOT_CONFIGURED":"SIMULATED"}/>')
s = s.replace('آخر قراءة: الآن • {nowIso()}', '{linkOk?"آخر اتصال":"آخر قراءة محاكاة"}: {nowIso()}')

start = s.index('    {page==="connections" &&')
end = s.index('\n\n    {page==="profiles" &&', start)
block = r'''    {page==="connections" && <div className="mt-3 p-4 rounded-3xl bg-white dark:bg-zinc-900 border"><h3 className="font-black text-xl mb-3">الاتصال بشبكة الشاتل و Siemens S7</h3>
      <div className="rounded-2xl border p-3 mb-3"><div className="font-black mb-1">1) اتصال الهاتف بإشارة Wi-Fi الصادرة من الشاتل</div>
        <div className="text-sm mb-2">{wifiStatus?.wifiConnected ? "الهاتف متصل بشبكة Wi-Fi: "+(wifiStatus.ssid||"اسم الشبكة غير متاح")+" • RSSI "+wifiStatus.rssi+" dBm" : "الهاتف غير متصل بشبكة Wi-Fi — اتصل بشبكة الشاتل أولاً"}</div>
        <div className="flex flex-wrap gap-2">
          <button onClick={async()=>{try{const w=await SmartTransport.wifiInfo();setWifiStatus(w);setTestResult(w.wifiConnected?"تم اكتشاف اتصال Wi-Fi على الهاتف"+(w.ssid?" — "+w.ssid:""):"لا يوجد اتصال Wi-Fi حالي على الهاتف");}catch(e:any){setTestResult(e?.message||String(e));}}} className="glove-btn px-4 rounded-full border font-bold">فحص Wi-Fi الهاتف</button>
          <button onClick={async()=>{try{await SmartTransport.openWifiSettings();setTestResult("اختر شبكة الشاتل من إعدادات الهاتف، ثم ارجع واضغط فحص Wi-Fi");}catch(e:any){setTestResult(e?.message||String(e));}}} className="glove-btn px-4 rounded-full bg-[#0ea5e9] text-white font-bold">فتح إعدادات Wi-Fi</button>
        </div><p className="text-xs opacity-60 mt-2">اختيار الشبكة يتم من نافذة إعدادات أندرويد. بعد الرجوع، التطبيق يكتشف اتصال Wi-Fi ويربط اتصالات PLC على شبكة Wi-Fi حتى لو لم يكن بها إنترنت.</p>
      </div>
      <div className="font-black mb-2">2) قناة Siemens S7 — الإعدادات المستخرجة من HMI Droid</div>
      <div className="grid md:grid-cols-2 gap-3">
        <label>البروتوكول<input readOnly value="Siemens S7 — ISO-on-TCP" className="w-full p-3 rounded-xl border bg-zinc-100 dark:bg-zinc-800 mt-1"/></label>
        <label>عنوان الشاتل IP<input value={connHost} onChange={e=>setConnHost(e.target.value)} className="w-full p-3 rounded-xl border bg-transparent mt-1"/></label>
        <label>Port<input type="number" value={connPort} onChange={e=>setConnPort(e.target.value)} className="w-full p-3 rounded-xl border bg-transparent mt-1"/></label>
        <label>Rack<input type="number" min="0" max="7" value={rack} onChange={e=>setRack(e.target.value)} className="w-full p-3 rounded-xl border bg-transparent mt-1"/></label>
        <label>Slot<input type="number" min="0" max="31" value={slot} onChange={e=>setSlot(e.target.value)} className="w-full p-3 rounded-xl border bg-transparent mt-1"/></label>
        <label>Timeout<input readOnly value="3000 ms" className="w-full p-3 rounded-xl border bg-zinc-100 dark:bg-zinc-800 mt-1"/></label>
      </div>
      <div className="flex flex-wrap gap-2 mt-3">
        <button onClick={async()=>{try{
          setRealLinkOk(false);setLiveValues(v=>({...v,[sel]:{}}));
          if(!SmartTransport.isNative()) throw new Error("الاتصال الحقيقي متاح داخل APK فقط.");
          const w=await SmartTransport.wifiInfo();setWifiStatus(w);
          if(!w.wifiConnected) throw new Error("الهاتف غير متصل بشبكة Wi-Fi. اتصل بإشارة الشاتل من إعدادات الهاتف أولاً.");
          const session=await openS7Session(connHost,Number(connPort),Number(rack),Number(slot),3000);
          setRealLinkOk(true);setLinkMsg("تمت مصافحة Siemens S7 بنجاح — جلسة حقيقية، بانتظار تعريف التاجات");
          setTestResult("نجحت مصافحة COTP و S7 Setup Communication مع "+session.host+":"+session.port+" — PDU "+session.pduLength+" بايت. لم تُقرأ قيم تشغيل لأن عناوين DB/Offset غير مُدخلة.");
        }catch(e:any){setRealLinkOk(false);setLinkMsg("غير متصل — فشل الاتصال الحقيقي");setTestResult("فشل الاتصال: "+(e?.message||String(e)));try{await SmartTransport.tcpClose();}catch{}}}} className="glove-btn px-5 rounded-full bg-[#0ea5e9] text-white font-black">اختبار اتصال S7 الحقيقي</button>
        {linkOk && <button onClick={async()=>{await SmartTransport.tcpClose().catch(()=>undefined);setRealLinkOk(false);setLiveValues(v=>({...v,[sel]:{}}));setLinkMsg("تم فصل جلسة الشاتل");setTestResult("تم فصل الاتصال");}} className="glove-btn px-5 rounded-full border font-black">فصل الاتصال</button>}
      </div>
      <div className="mt-3 p-3 rounded-xl bg-amber-500/10 text-sm"><b>تنبيه:</b> نجاح المصافحة يثبت اتصال الهاتف بالـ PLC وتفاوض S7 فقط. قيم البطارية والسرعة والموضع لا تُعرض كقراءات حقيقية حتى إدخال DB وOffset ونوع كل Tag. أوامر الكتابة إلى PLC غير مدعومة.</div>
      {testResult && <p className="mt-2 font-bold break-words">{testResult}</p>}
      <p className="text-xs opacity-60 mt-2">المتصفح للمحاكاة فقط. اتصال Wi-Fi وS7 الأصلي يعملان داخل APK.</p></div>}'''
s = s[:start] + block + s[end:]
app.write_text(s, encoding="utf-8")

schema = root / "src/core/profile/schema.ts"
schema_text = schema.read_text(encoding="utf-8")
schema_text = schema_text.replace(
  'link:{transport:"tcp",protocol:"modbus-tcp",host:"",port:502,unitId:1,timeoutMs:3000,pollMs:500,maxBlockRegs:55,wordSwap:false,pollOptimizer:true}',
  'link:{transport:"tcp",protocol:"siemens-s7",host:"192.168.0.254",port:102,unitId:1,timeoutMs:3000,pollMs:1000,maxBlockRegs:55,wordSwap:false,pollOptimizer:true,rack:0,slot:1}'
)
schema.write_text(schema_text, encoding="utf-8")

manifest = root / "android/app/src/main/AndroidManifest.xml"
m = manifest.read_text(encoding="utf-8")
if 'android.permission.ACCESS_WIFI_STATE' not in m:
    m = m.replace('<uses-permission android:name="android.permission.INTERNET" />',
      '<uses-permission android:name="android.permission.INTERNET" />\n    <uses-permission android:name="android.permission.ACCESS_WIFI_STATE" />\n    <uses-permission android:name="android.permission.CHANGE_WIFI_STATE" />')
manifest.write_text(m, encoding="utf-8")

print("Applied Android Wi-Fi binding + S7 ISO-on-TCP handshake + truthful live/simulation UI.")
