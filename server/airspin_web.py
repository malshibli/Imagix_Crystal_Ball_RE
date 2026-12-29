import base64, hmac, io, json, os, pathlib, subprocess, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from openai import OpenAI
import imagix_openai as adapter
ROOT=pathlib.Path(__file__).resolve().parents[1]
PASS=os.getenv("AIRSPIN_ACCESS_CODE","")
KEY=os.getenv("OPENAI_API_KEY","")
LOCK=threading.Lock()
LAST=0
HISTORY=[]
class Handler(BaseHTTPRequestHandler):
 def log_message(self,*args): pass
 def respond(self,status,body,mime="application/json"):
  self.send_response(status);self.send_header("Content-Type",mime);self.send_header("Content-Length",str(len(body)));self.send_header("Cache-Control","no-store");self.send_header("X-Content-Type-Options","nosniff");self.end_headers();self.wfile.write(body)
 def json(self,status,obj): self.respond(status,json.dumps(obj).encode())
 def do_GET(self):
  path=urlsplit(self.path).path
  if path in ("/","/index.html"):return self.respond(200,(ROOT/"airspin/index.html").read_bytes(),"text/html; charset=utf-8")
  if path=="/assets/eb_pwon.gif":return self.respond(200,(ROOT/"assets/eb_pwon.gif").read_bytes(),"image/gif")
  if path=="/health":return self.json(200,{"version":"2.1"})
  if path=="/api/status":
   state="unavailable"
   try:
    with urllib.request.urlopen("http://imagix-openai.railway.internal:9001/api/status",timeout=3) as r:
     if json.load(r).get("version")=="2.0":state="online"
   except Exception:pass
   return self.json(200,{"gateway":state,"voice":"protected" if PASS and KEY else "not configured"})
  self.json(404,{"error":"Not found"})
 def do_POST(self):
  global LAST
  if urlsplit(self.path).path!="/api/voice":return self.json(404,{"error":"Not found"})
  if not PASS or not KEY:return self.json(503,{"error":"Private voice access is not configured"})
  if not hmac.compare_digest(self.headers.get("X-Access-Code",""),PASS):return self.json(403,{"error":"Invalid access code"})
  try:n=int(self.headers.get("Content-Length","0"))
  except ValueError:return self.json(400,{"error":"Invalid length"})
  if not 0<n<=1000000:return self.json(413,{"error":"Request too large"})
  if not LOCK.acquire(False):return self.json(429,{"error":"Voice turn busy"})
  try:
   if time.monotonic()-LAST<8:return self.json(429,{"error":"Please allow 8 seconds between turns"})
   LAST=time.monotonic();body=self.rfile.read(n)
   client=OpenAI(api_key=KEY,timeout=25,max_retries=0)
   if self.headers.get("Content-Type","").startswith("application/json"):
    text=json.loads(body).get("text","")
    if not isinstance(text,str) or not text.strip() or len(text)>500:return self.json(400,{"error":"Invalid text"})
   else:
    pcm=subprocess.run(["ffmpeg","-nostdin","-loglevel","error","-i","pipe:0","-t","8","-f","s16le","-ar","16000","-ac","1","pipe:1"],input=body,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=12,check=True).stdout
    text=client.audio.transcriptions.create(model=adapter.STT,file=("utterance.wav",adapter.wav_bytes(pcm),"audio/wav")).text[:500]
   # Separate protected browser test path, not a physical device protocol turn.
   result=client.responses.create(model=os.getenv("AIRSPIN_TEXT_MODEL","gpt-5-mini"),input=[{"role":"developer","content":adapter.INSTRUCTIONS},{"role":"user","content":json.dumps({"recent":HISTORY[-4:],"request":text})}],max_output_tokens=300)
   answer=result.output_text[:1500]
   if not answer:raise ValueError("empty response")
   speech=client.audio.speech.create(model=os.getenv("AIRSPIN_TTS_MODEL","gpt-4o-mini-tts"),voice="alloy",input=answer,response_format="opus")
   data=speech.content
   HISTORY.append({"user":text,"assistant":answer});del HISTORY[:-4]
   self.json(200,{"answer":answer,"audio":base64.b64encode(data).decode()})
  except Exception as e:self.json(502,{"error":"Voice test failed: "+type(e).__name__})
  finally:LOCK.release()
if __name__=="__main__":
 ThreadingHTTPServer(("0.0.0.0",int(os.getenv("PORT","8080"))),Handler).serve_forever()
