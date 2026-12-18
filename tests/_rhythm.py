"""A local rhythm page for the stream mode of wait_for_pixel (tests and measurements).

Four lanes, notes fall at 400 px/s onto a hit line at y=320 (the hit box is y 300 to 340). Each note has a
known time `at` (ms after start) when its leading edge reaches the line. The page scores a note a hit when
exactly one keydown of its lane (not a repeat) comes within WINDOW ms of `at`; a second keydown in the window
is a double press and counts as a miss, and a long note also needs its key held until its tail has passed the
line (keyup from tail - 120 ms). Keydowns that belong to no note are strays.
"""
import json
import random

SPEED = 400          # px per second
LINE = 320
WINDOW = 100         # ms either side of the crossing
LANE_W = 120
KEYS = ["d", "f", "j", "k"]
SHORT, LONG = 30, 160   # px


def schedule(seed=7, seconds=8.0, per_second=6.8, long_every=7, varied=False):
    """Notes {lane, at, len}: about per_second a second, some lanes at once, some long notes. A lane's next
    note comes at least 450 ms after a short one and 900 ms after a long one."""
    rnd = random.Random(seed)
    free = [0.0] * 4
    notes, t, n = [], 1500.0, 0
    while t < 1500 + seconds * 1000:
        want = 2 if rnd.random() < 0.4 else 1
        lanes = [l for l in range(4) if free[l] <= t]
        rnd.shuffle(lanes)
        for l in lanes[:want]:
            n += 1
            long = n % long_every == 0
            length = LONG if long else SHORT
            note = {"lane": l, "at": round(t), "len": length}
            if varied:      # the note shows once its leading edge is `show` px high: seen at varying heights of a tall box
                note["show"] = rnd.randint(130, 290)
            notes.append(note)
            free[l] = t + (900 if long else 450)
        t += 1000.0 / per_second * (1.5 if want == 1 else 1.0) * rnd.uniform(0.8, 1.2) if want else 160
    return notes


PAGE = """<!doctype html><body style="margin:0;background:#222;overflow:hidden"><script>
const V=%(speed)d, LINE=%(line)d, W=%(window)d, KEYS=%(keys)s, NOTES=%(notes)s;
let t0=null; const downs=[], ups=[]; window.finished=false;
for (let i=0;i<4;i++){const z=document.createElement('div');
 z.style.cssText='position:absolute;left:'+(i*%(lane_w)d)+'px;top:300px;width:100px;height:40px;background:#334;';
 document.body.appendChild(z);}
const line=document.createElement('div');
line.style.cssText='position:absolute;left:0;top:'+(LINE-1)+'px;width:480px;height:2px;background:#556;';
document.body.appendChild(line);
const els=NOTES.map(n=>{const d=document.createElement('div');
 d.style.cssText='position:absolute;top:0;will-change:transform;transform:translateY(-1000px);left:'+(n.lane*%(lane_w)d+5)+'px;width:90px;height:'+n.len+'px;background:#ff0000;';
 document.body.appendChild(d);return d;});
addEventListener('keydown',e=>{const l=KEYS.indexOf(e.key); if(l<0||t0===null)return;
 downs.push({lane:l,t:performance.now()-t0,repeat:e.repeat,trusted:e.isTrusted});});
addEventListener('keyup',e=>{const l=KEYS.indexOf(e.key); if(l<0||t0===null)return;
 ups.push({lane:l,t:performance.now()-t0});});
function frame(){ if(t0===null)return; const t=performance.now()-t0;
 NOTES.forEach((n,i)=>{const bottom=(t-n.at)*V/1000+LINE, top=bottom-n.len;
  els[i].style.visibility=(n.show===undefined||bottom>=n.show)?'visible':'hidden';
  if(bottom>-50&&top<760) els[i].style.transform='translateY('+top+'px)'; else if(els[i].dataset.p!=='x'){els[i].style.transform='translateY(-1000px)';els[i].dataset.p='x';}});
 if(t>NOTES[NOTES.length-1].at+1500) window.finished=true;
 requestAnimationFrame(frame);}
window.start=(delay)=>{t0=performance.now()+delay; requestAnimationFrame(frame); return Date.now()+delay;};
window.score=()=>{const res=[];let strays=0;const used=new Set();
 NOTES.forEach((n,i)=>{const ds=downs.filter(d=>d.lane===n.lane&&!d.repeat&&Math.abs(d.t-n.at)<=W);
  ds.forEach(d=>used.add(d)); let r='missed';
  if(ds.length>1) r='double';
  else if(ds.length===1){ r='hit';
   if(n.len>%(short)d){const tail=n.at+n.len*1000/V; const up=ups.find(u=>u.lane===n.lane&&u.t>=ds[0].t);
    if(!up||up.t<tail-120) r='released_early'; else if(up.t>tail+400) r='held_too_long';}}
  res.push({i,lane:n.lane,at:n.at,len:n.len,result:r,errs:ds.map(d=>Math.round(d.t-n.at))});});
 downs.forEach(d=>{if(!used.has(d)&&!d.repeat)strays++;});
 const c={};res.forEach(r=>c[r.result]=(c[r.result]||0)+1);
 return JSON.stringify({notes:NOTES.length,counts:c,hits:c.hit||0,strays,
   repeats:downs.filter(d=>d.repeat).length,untrusted:downs.filter(d=>!d.trusted).length,
   downs:downs.length,rows:res});};
</script></body>"""


def page_html(notes):
    return PAGE % {"speed": SPEED, "line": LINE, "window": WINDOW, "keys": json.dumps(KEYS),
                   "notes": json.dumps(notes), "lane_w": LANE_W, "short": SHORT}


def lane_boxes(tall=False):
    """The hit boxes; tall ones span y 120 to 340, so a note that shows late is seen low in the box."""
    y, h = (120, 220) if tall else (300, 40)
    return [{"x": i * LANE_W + 5, "y": y, "width": 90, "height": h} for i in range(4)]
