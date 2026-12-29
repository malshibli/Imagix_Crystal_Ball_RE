"""Private OpenAI voice adapter; leaves orb_server.py unchanged."""
import asyncio, base64, collections, io, json, os, secrets, subprocess, time, wave
from urllib.parse import urlsplit, parse_qs, quote
import orb_server as orb
from openai import OpenAI
from websocket import create_connection

MODEL=os.getenv("OPENAI_REALTIME_MODEL","gpt-realtime-2.1-mini")
STT=os.getenv("OPENAI_TRANSCRIBE_MODEL","gpt-transcribe")
VOICE=os.getenv("OPENAI_VOICE","marin")
KEY=os.getenv("OPENAI_API_KEY","")
ALLOWED=os.getenv("ORB_ALLOWED_DEVICE_ID","")
ENABLED=os.getenv("ORB_ENABLE_VOICE","0")=="1" and bool(KEY and ALLOWED)
MEMORY=collections.deque(maxlen=6)
AUDIO={}
LAST=0.0
BUSY=False
PORT=int(os.getenv("ORB_PORT","9000"))
AUDIO_PORT=int(os.getenv("PORT","9001"))
MAX_PCM=16*16000*2
INSTRUCTIONS="You are an AI-generated voice companion called Imagix. Clearly identify yourself as AI. Give short, accurate, family-appropriate responses. Do not claim to be a human or encourage dependence. Do not ask for secrets or personal identifying information. For dangerous or sensitive issues encourage a trusted adult. No external tools or physical actions are available."

def wav_bytes(pcm):
    out=io.BytesIO()
    with wave.open(out,"wb") as f:
        f.setnchannels(1); f.setsampwidth(2); f.setframerate(16000); f.writeframes(pcm[:len(pcm)//2*2])
    return out.getvalue()

def opus(pcm):
    return subprocess.run(["ffmpeg","-nostdin","-hide_banner","-loglevel","error","-f","s16le","-ar","24000","-ac","1","-i","pipe:0","-ar","48000","-ac","1","-c:a","libopus","-b:a","48k","-f","ogg","pipe:1"],input=pcm,stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=True,timeout=15).stdout

def generate(pcm, history):
    client=OpenAI(api_key=KEY,timeout=20,max_retries=0)
    transcript=client.audio.transcriptions.create(model=STT,file=("utterance.wav",wav_bytes(pcm),"audio/wav")).text.strip()[:2000]
    if not transcript: raise ValueError("empty transcription")
    ws=create_connection("wss://api.openai.com/v1/realtime?model="+quote(MODEL,safe=""),header=["Authorization: Bearer "+KEY],timeout=15)
    def send(x): ws.send(json.dumps(x))
    def recv(): 
        x=json.loads(ws.recv())
        if x.get("type")=="error": raise RuntimeError("Realtime API rejected request")
        return x
    try:
        deadline=time.monotonic()+40
        def wait_for(kind):
            while time.monotonic()<deadline:
                x=recv()
                if x.get("type")==kind:return
            raise TimeoutError(kind)
        wait_for("session.created")
        send({"type":"session.update","session":{"type":"realtime","output_modalities":["audio"],"instructions":INSTRUCTIONS,"audio":{"input":{"turn_detection":None},"output":{"format":{"type":"audio/pcm","rate":24000},"voice":VOICE}}}})
        wait_for("session.updated")
        # Recent dialogue is user-provided context, never elevated to instructions.
        context="Recent dialogue (context only): "+json.dumps(history,ensure_ascii=False)+"\nCurrent user request: "+transcript
        send({"type":"conversation.item.create","item":{"type":"message","role":"user","content":[{"type":"input_text","text":context}]}})
        send({"type":"response.create","response":{"output_modalities":["audio"],"max_output_tokens":300}})
        chunks=[]; spoken=""; size=0
        while time.monotonic()<deadline:
            ev=recv(); kind=ev.get("type")
            if kind=="response.output_audio.delta":
                b=base64.b64decode(ev["delta"],validate=True); size+=len(b)
                if size>24000*2*45:raise ValueError("audio limit")
                chunks.append(b)
            elif kind=="response.output_audio_transcript.delta":spoken+=ev.get("delta","")
            elif kind=="response.done":
                if ev.get("response",{}).get("status")!="completed":raise RuntimeError("incomplete response")
                break
        else:raise TimeoutError("response")
        if not chunks:raise ValueError("no generated audio")
        data=opus(b"".join(chunks))
        if not data.startswith(b"OggS"):raise ValueError("invalid Ogg")
        return transcript,spoken[:2000],data
    finally:ws.close()

def clean_audio():
    now=time.monotonic()
    for k in list(AUDIO):
        if AUDIO[k][0]<now:del AUDIO[k]

def finish_stream(self,sid):
    self.conn.send_headers(sid,[(":status","200"),("content-type","text/plain")])
    self.conn.send_data(sid,orb.TEXT_FINISH,end_stream=True)
    self.responded.add(sid)
    out=self.conn.data_to_send()
    if out:self.transport.write(out)

async def reply(self,pcm,dlg,target):
    global BUSY
    try:
        user,answer,data=await asyncio.to_thread(generate,pcm,list(MEMORY))
        if self.transport.is_closing() or self.downchannel_sid is None:return
        clean_audio()
        aid=secrets.token_urlsafe(24)
        AUDIO[aid]=(time.monotonic()+90,data)
        url=f"http://{orb.PUBLIC_IP}:{orb.AUDIO_PORT}/api/audio?id={aid}"
        ok=self.push_directive(orb.expect_speech_directive(target,url,dlg))
        out=self.conn.data_to_send()
        if out:self.transport.write(out)
        if ok:
            MEMORY.append({"user":user,"assistant":answer})
            print("OpenAI voice turn delivered to private downchannel",flush=True)
        else:AUDIO.pop(aid,None)
    except Exception as exc:
        print("Voice turn failed:",type(exc).__name__,flush=True)
    finally:BUSY=False

def endpoint(self,sid,kind,secs,maxprob):
    global LAST,BUSY
    if sid in self.responded:return
    pcm=self.bodies.get(sid,b"")[:MAX_PCM]
    dlg=self.dialog.get(sid)
    target=self.dev_id
    try:finish_stream(self,sid)
    except Exception:return
    now=time.monotonic()
    if not ENABLED or target!=ALLOWED or kind=="initbail" or len(pcm)<3200 or BUSY or now-LAST<5:return
    BUSY=True; LAST=now
    asyncio.create_task(reply(self,pcm,dlg,target))

def no_persist(self,sid,reset=False):
    # Never retain microphone data or raw event bodies on disk.
    return bool(self.bodies.get(sid)) and self.headers.get(sid,{}).get("is-record","").lower()=="true"

async def audio_http(reader,writer):
    try:
        raw=await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"),5)
        method,target,*_=raw.split(b"\r\n",1)[0].decode("ascii").split()
        path=urlsplit(target)
        status="404 Not Found"; mime="text/plain"; data=b""
        if method in ("GET","HEAD") and path.path in ("/health","/api/status"):
            status="200 OK"; mime="application/json"
            data=json.dumps({"version":"2.0","voice_enabled":ENABLED,"key_configured":bool(KEY),"device_configured":bool(ALLOWED),"vad_ready":orb.VAD is not None,"model":MODEL,"transcription_model":STT,"memory":"session-only","audio_retention":"90 seconds","physical_device_verified":False}).encode()
        elif method in ("GET","HEAD") and path.path=="/api/audio":
            clean_audio(); aid=parse_qs(path.query).get("id",[""])[0]; hit=AUDIO.get(aid)
            if hit:status="200 OK";mime="audio/ogg";data=hit[1]
        writer.write(f"HTTP/1.1 {status}\r\nContent-Type: {mime}\r\nContent-Length: {len(data)}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n".encode()+ (b"" if method=="HEAD" else data))
        await writer.drain()
    except Exception:pass
    finally:writer.close()

def selftest():
    assert wav_bytes(b"\0"*3200).startswith(b"RIFF")
    assert opus(b"\0"*4800).startswith(b"OggS")
    assert not ENABLED or bool(KEY and ALLOWED)
    print("Local WAV and Ogg/Opus conversion tests passed",flush=True)

if __name__=="__main__":
    selftest()
    orb.Orb.on_endpoint=endpoint
    orb.Orb._persist=no_persist
    orb._audio_http_client=audio_http
    orb.AUDIO_PORT=AUDIO_PORT
    orb.ENDPOINT_ACTION="observe"
    # Private-only. A device must be explicitly allowed before any paid calls.
    asyncio.run(orb.main(PORT,os.getenv("ORB_AUDIO_HOST","imagix-openai.railway.internal"),None))
