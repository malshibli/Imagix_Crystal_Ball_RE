from PIL import Image
import base64, hmac, io, json, os, pathlib, subprocess, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from openai import OpenAI
import imagix_openai as adapter
ROOT=pathlib.Path(__file__).resolve().parents[1]
# Keep the original asset intact. Select a stable contiguous interval by
# foreground coverage and similarity to a representative character frame.
from PIL import ImageChops, ImageOps, ImageStat
SOURCE=[]
with Image.open(ROOT/"assets/eb_pwon.gif") as gif:
 for i in range(gif.n_frames):
  gif.seek(i)
  rgba=gif.convert("RGBA")
  rgb=Image.new("RGB",rgba.size);rgb.paste(rgba,mask=rgba.getchannel("A"))
  gray=rgb.convert("L")
  mask=gray.point(lambda x:255 if x>24 else 0)
  bbox=mask.getbbox()
  if not bbox:continue
  w,h=rgb.size;x0,y0,x1,y1=bbox
  coverage=mask.histogram()[255]/(w*h)
  span=max((x1-x0)/w,(y1-y0)/h)
  thumb=rgb.resize((48,48),Image.Resampling.BOX)
  SOURCE.append((i,rgb,int(gif.info.get("duration",40)),coverage,span,thumb))
if not SOURCE:raise RuntimeError("Original animation is empty")
# Reject extreme size and fill. Select a central exemplar among plausible poses.
candidates=[x for x in SOURCE if .025<=x[3]<=.34 and .42<=x[4]<=.96]
if not candidates:candidates=sorted(SOURCE,key=lambda x:abs(x[3]-.15)+abs(x[4]-.7))[:1]
def diff(a,b):
 return sum(ImageStat.Stat(ImageChops.difference(a[5],b[5])).mean)/3
sample=candidates[::max(1,len(candidates)//50)]
anchor=min(sample,key=lambda a:sum(diff(a,b) for b in sample)/len(sample)+35*abs(a[3]-.15))
near=[x for x in candidates if abs(x[3]-anchor[3])<=max(.025,anchor[3]*.32) and abs(x[4]-anchor[4])<=.12 and diff(x,anchor)<=15]
runs=[]
for x in near:
 if not runs or x[0]!=runs[-1][-1][0]+1:runs.append([])
 runs[-1].append(x)
run=max(runs,key=lambda q:(len(q),-min(diff(x,anchor) for x in q))) if runs else [anchor]
run=run[:48]
# Use the same original canvas size; no per-frame zoom or synthetic character.
FRAMES=[]
for x in run:
 buf=io.BytesIO();x[1].save(buf,format="PNG");FRAMES.append((buf.getvalue(),max(40,min(200,x[2]))))
IDLE=min(range(len(run)),key=lambda i:diff(run[i],anchor))
print("Original stable frame selection:",len(FRAMES),"of",len(SOURCE),"idle",IDLE,flush=True)
# Preserve every original startup frame up to the selected stable pose.
BOOT=[]
with Image.open(ROOT/"assets/eb_pwon.gif") as gif:
 for i in range(run[IDLE][0]+1):
  gif.seek(i);buf=io.BytesIO();gif.convert("RGBA").save(buf,format="PNG")
  BOOT.append((buf.getvalue(),max(20,min(250,int(gif.info.get("duration",40))))))
PASS=os.getenv("AIRSPIN_ACCESS_CODE","")
LIMIT=20
COUNT=0
DAY=""
ROLES={"PETRA":"executive coordinator","NOVA":"creative companion","ATLAS":"research guide","VECTOR":"engineering assistant","SCRIBE":"knowledge organizer","SENTINEL":"risk reviewer"}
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
  if path=="/health":return self.json(200,{"version":"2.1.3","original_frames":len(FRAMES),"source_frames":len(SOURCE)})
  if path=="/api/boot-frames":return self.json(200,{"frames":[{"url":"/boot-frame/"+str(i),"duration":f[1]} for i,f in enumerate(BOOT)]})
  if path.startswith("/boot-frame/"):
   try:
    i=int(path.rsplit("/",1)[1]);assert 0<=i<len(BOOT);return self.respond(200,BOOT[i][0],"image/png")
   except (ValueError,AssertionError):return self.json(404,{"error":"Frame not found"})
  if path=="/api/original-frames":return self.json(200,{"idle":IDLE,"source_count":len(SOURCE),"frames":[{"url":"/original-frame/"+str(i),"duration":f[1]} for i,f in enumerate(FRAMES)]})
  if path.startswith("/original-frame/"):
   try:
    i=int(path.rsplit("/",1)[1]);assert 0<=i<len(FRAMES);return self.respond(200,FRAMES[i][0],"image/png")
   except (ValueError,AssertionError):return self.json(404,{"error":"Frame not found"})
  if path=="/api/status":
   state="unavailable"
   try:
    with urllib.request.urlopen("http://imagix-openai.railway.internal:9001/api/status",timeout=3) as r:
     if json.load(r).get("version")=="2.0":state="online"
   except Exception:pass
   return self.json(200,{"gateway":state,"voice":"limited" if KEY else "not configured"})
  self.json(404,{"error":"Not found"})
 def do_POST(self):
  global LAST,COUNT,DAY
  if urlsplit(self.path).path!="/api/voice":return self.json(404,{"error":"Not found"})
  if not KEY:return self.json(503,{"error":"Voice is not configured"})
  if self.headers.get("Origin") and self.headers.get("Origin")!="https://"+self.headers.get("Host",""):return self.json(403,{"error":"Origin not allowed"})
  try:n=int(self.headers.get("Content-Length","0"))
  except ValueError:return self.json(400,{"error":"Invalid length"})
  if not 0<n<=1000000:return self.json(413,{"error":"Request too large"})
  if not LOCK.acquire(False):return self.json(429,{"error":"Voice turn busy"})
  try:
   if time.monotonic()-LAST<8:return self.json(429,{"error":"Please allow 8 seconds between turns"})
   day=time.strftime("%Y-%m-%d",time.gmtime())
   if DAY!=day:DAY=day;COUNT=0
   if COUNT>=LIMIT:return self.json(429,{"error":"Daily laboratory voice allowance exhausted"})
   COUNT+=1;LAST=time.monotonic();body=self.rfile.read(n)
   role=self.headers.get("X-Personality","PETRA")
   if role not in ROLES:role="PETRA"
   client=OpenAI(api_key=KEY,timeout=25,max_retries=0)
   if self.headers.get("Content-Type","").startswith("application/json"):
    text=json.loads(body).get("text","")
    if not isinstance(text,str) or not text.strip() or len(text)>500:return self.json(400,{"error":"Invalid text"})
   else:
    pcm=subprocess.run(["ffmpeg","-nostdin","-loglevel","error","-i","pipe:0","-t","8","-f","s16le","-ar","16000","-ac","1","pipe:1"],input=body,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=12,check=True).stdout
    text=client.audio.transcriptions.create(model=adapter.STT,file=("utterance.wav",adapter.wav_bytes(pcm),"audio/wav")).text[:500]
   # Separate protected browser test path, not a physical device protocol turn.
   result=client.responses.create(model=os.getenv("AIRSPIN_TEXT_MODEL","gpt-5.4-mini"),input=[{"role":"developer","content":adapter.INSTRUCTIONS+" Adopt the name "+role+" and role "+ROLES[role]+". This is a simulated personality, not a connected external agent. Respond in plain spoken text without Markdown."},{"role":"user","content":json.dumps({"request":text})}],max_output_tokens=300)
   answer=result.output_text[:1500].replace("**","").replace("### ","")
   if not answer:raise ValueError("empty response")
   speech=client.audio.speech.create(model=os.getenv("AIRSPIN_TTS_MODEL","gpt-4o-mini-tts"),voice="alloy",input=answer,response_format="opus")
   data=speech.content
   # Public test: do not share conversation memory between visitors.
   self.json(200,{"answer":answer,"audio":base64.b64encode(data).decode()})
  except Exception as e:self.json(502,{"error":"Voice test failed: "+type(e).__name__})
  finally:LOCK.release()
if __name__=="__main__":
 ThreadingHTTPServer(("0.0.0.0",int(os.getenv("PORT","8080"))),Handler).serve_forever()
