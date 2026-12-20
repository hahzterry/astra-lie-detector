"""Original signal measurement engine. No identity, emotion, or honesty inference."""
from pathlib import Path
import subprocess, json, math, array, sys
from statistics import median
from tempfile import TemporaryDirectory
import numpy as np

MAX_SECONDS=60
LIMITS=["-protocol_whitelist","file,pipe","-format_whitelist","mov,avi,matroska,webm"]
def run(cmd, timeout):
    p=subprocess.run(cmd,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout,check=False)
    if p.returncode: raise ValueError("Unable to decode this video. Try MP4, MOV, or WebM.")
    return p.stdout
def probe(path):
    obj=json.loads(run(["ffprobe","-v","error",*LIMITS,"-show_entries","format=duration:stream=codec_type,width,height:stream_disposition=attached_pic","-of","json",str(path)],15))
    duration=float(obj.get("format",{}).get("duration","nan"))
    if not math.isfinite(duration) or duration<.2 or duration>MAX_SECONDS+.01: raise ValueError("Choose a video between 0.2 and 60 seconds.")
    streams=obj.get("streams",[])
    videos=[s for s in streams if s.get("codec_type")=="video" and not s.get("disposition",{}).get("attached_pic")]
    if not videos or any(s.get("width",0)*s.get("height",0)>4096*2160 for s in videos): raise ValueError("A video stream up to 4K is required.")
    return duration,any(s.get("codec_type")=="audio" for s in streams)
def estimate_pitch(signal):
    x=signal.astype(np.float64)
    if len(x)<800: return None
    x-=x.mean()
    energy=np.dot(x,x)
    if energy < .01: return None
    corr=np.correlate(x,x,mode="full")[len(x)-1:]/energy
    # Search 70–400 Hz, requiring a local peak and substantial periodicity.
    candidates=[i for i in range(40,min(229,len(corr)-1)) if corr[i]>=.68 and corr[i]>=corr[i-1] and corr[i]>corr[i+1]]
    if not candidates: return None
    best=max(corr[i] for i in candidates)
    lag=next(i for i in candidates if corr[i]>=best*.9)
    return round(16000/lag,1)
def analyze(path):
    duration,has_audio=probe(path)
    with TemporaryDirectory() as tmp:
        root=Path(tmp)
        command=["ffmpeg","-v","error","-nostdin","-threads","1","-filter_threads","1",*LIMITS,"-i",str(path),"-t",str(MAX_SECONDS),"-map","0:V:0","-an","-vf","fps=10,scale=160:90,format=gray","-threads","1","-pix_fmt","gray","-f","rawvideo",str(root/"video.raw")]
        if has_audio: command += ["-t",str(MAX_SECONDS),"-map","0:a:0","-vn","-ac","1","-ar","16000","-f","s16le",str(root/"audio.raw")]
        run(command,85)
        frames=np.fromfile(root/"video.raw",dtype=np.uint8)
        if len(frames)%14400: raise ValueError("Incomplete video frames.")
        frames=frames.reshape((-1,14400))
        audio=np.fromfile(root/"audio.raw",dtype="<i2").astype(float)/32768 if has_audio else np.array([])
        rows=[]
        for i,frame in enumerate(frames[:600]):
            motion=None if not i else round(float(np.abs(frame.astype(np.int16)-frames[i-1].astype(np.int16)).mean()),2)
            samples=audio[i*1600:(i+1)*1600]
            db=round(20*math.log10(max(1e-5,float(np.sqrt(np.mean(samples*samples))))),1) if len(samples) else None
            pitch=estimate_pitch(samples) if db is not None and db>-45 else None
            rows.append({"time_s":round(i*.1,1),"motion":motion,"level_dbfs":db,"pitch_hz":pitch})
    if not rows: raise ValueError("No playable measurements found.")
    levels=[x["level_dbfs"] for x in rows if x["level_dbfs"] is not None]
    pitches=[x["pitch_hz"] for x in rows if x["pitch_hz"] is not None]
    threshold=min(-35,max(-60,float(np.percentile(levels,90))-24)) if levels else None
    quiet=[]; start=None; end=min(duration,len(rows)/10)
    for i in range(len(rows)+1):
        is_quiet=i<len(rows) and threshold is not None and rows[i]["level_dbfs"] is not None and rows[i]["level_dbfs"]<=threshold
        if is_quiet and start is None:start=i/10
        elif not is_quiet and start is not None:
            stop=min(i/10,end)
            if stop-start>=.399:quiet.append([round(start,2),round(stop,2)])
            start=None
    candidates=[]
    for i,r in enumerate(rows[1:],1):
        prev=rows[i-1]; notes=[]
        if r["motion"] is not None and r["motion"]>=12:notes.append("Picture change — camera, lighting or movement may contribute.")
        if r["level_dbfs"] is not None and prev["level_dbfs"] is not None and r["level_dbfs"]-prev["level_dbfs"]>=10 and r["level_dbfs"]>-35:notes.append("Audio level increased by at least 10 dB.")
        if r["pitch_hz"] and prev["pitch_hz"] and abs(12*math.log2(r["pitch_hz"]/prev["pitch_hz"]))>=3:notes.append("Estimated audio periodicity changed.")
        if notes:candidates.append((r["time_s"],notes))
    highlights=[]
    for t,notes in sorted(candidates,key=lambda e:(-len(e[1]),e[0])):
        if all(abs(t-x["time_s"])>=1 for x in highlights):highlights.append({"time_s":t,"observations":notes})
        if len(highlights)>=8:break
    return {"kind":"measured","duration_s":round(end,2),"sample_count":len(rows),"sample_rate_hz":10,"audio_track":has_audio,"median_pitch_hz":round(median(pitches),1) if pitches else None,"peak_level_dbfs":max(levels) if levels else None,"quiet_intervals_s":quiet,"moments":sorted(highlights,key=lambda x:x["time_s"]),"rows":rows,"limits":"Picture change, sound levels, and estimated audio periodicity only. These cannot determine honesty, identity, or emotional state. Silence may reflect the recording rather than the speaker."}
