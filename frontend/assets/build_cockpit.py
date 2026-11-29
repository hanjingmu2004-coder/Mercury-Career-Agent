"""Original monochrome Mercury observation cockpit, rendered as ordered-dither pixel art."""
from PIL import Image, ImageDraw, ImageFilter
import math, random
from pathlib import Path

W,H=460,258
rng=random.Random(73)
im=Image.new('L',(W,H),0); d=ImageDraw.Draw(im)
cx,cy=230,129
def ellipse(x,y,rx,ry,fill):
    d.ellipse((x-rx,y-ry,x+rx,y+ry),fill=fill)
def poly(points,fill): d.polygon(points,fill=fill)
# enclosure and perspective ribs
poly([(0,0),(460,0),(460,258),(0,258)],12)
poly([(0,16),(72,7),(156,18),(130,67),(0,87)],43)
poly([(460,16),(388,7),(304,18),(330,67),(460,87)],38)
poly([(0,47),(75,33),(113,54),(92,164),(0,192)],51)
poly([(460,47),(385,33),(347,54),(368,164),(460,192)],43)
for side in (0,1):
    def p(x,y): return (W-x,y) if side else (x,y)
    def shape(pts,v): poly([p(x,y) for x,y in pts],v)
    shape([(8,73),(40,66),(72,44),(106,54),(93,79),(42,93),(8,97)],26)
    shape([(5,104),(82,86),(91,98),(75,122),(5,132)],7)
    shape([(3,137),(71,125),(93,141),(89,164),(0,177)],24)
    shape([(0,181),(89,164),(117,176),(124,220),(0,246)],58)
    shape([(0,186),(88,176),(107,188),(110,213),(0,236)],16)
    shape([(12,193),(82,185),(94,192),(96,202),(15,218)],32)
    for j in range(7):
        x=19+j*9;y=198-j*1.3
        d.line([p(x,y),p(x+5,y-1)],fill=90 if j%3==0 else 47,width=2)
    for y in (106,112,119,145,150,156): d.line([p(5,y),p(67,y-13)],fill=46,width=1)
    for x,y in [(30,52),(43,45),(62,39),(23,174),(99,175),(113,218)]: ellipse(*p(x,y),2,2,106)
# broad circular observation window; concentric metal rims lit from upper left
ellipse(cx,cy,126,121,16);ellipse(cx,cy,118,114,49);ellipse(cx,cy,110,106,35)
for deg in range(0,360,2):
    a=math.radians(deg);light=max(0,math.cos(a-3.55));v=int(32+light*97)
    d.arc((cx-108,cy-104,cx+108,cy+104),deg,deg+2,fill=v,width=9)
ellipse(cx,cy,99,96,3);ellipse(cx,cy,96,93,0)
for deg in range(0,360,30):
    a=math.radians(deg);x=cx+114*math.cos(a);y=cy+110*math.sin(a);ellipse(x,y,2,2,92);ellipse(x,y,1,1,25)
# Side structural pipes and instrument consoles.
for side in (0,1):
    def p(x,y):return (W-x,y) if side else (x,y)
    d.line([p(101,42),p(92,96),p(97,151),p(115,187)],fill=19,width=9)
    d.line([p(101,42),p(92,96),p(97,151),p(115,187)],fill=67,width=3)
    d.line([p(58,63),p(50,118),p(62,154)],fill=79,width=3)
    for y in range(69,126,8):d.line([p(29,y),p(57,y-3)],fill=35,width=2)
# lower control panel, framing empty space
poly([(0,240),(89,223),(147,198),(167,188),(293,188),(313,198),(371,223),(460,240),(460,258),(0,258)],6)
poly([(0,240),(89,223),(147,198),(164,193),(169,201),(96,234),(0,255)],48)
poly([(460,240),(371,223),(313,198),(296,193),(291,201),(364,234),(460,255)],34)
# sparse stars inside window
for _ in range(65):
    x=rng.randrange(135,326);y=rng.randrange(37,221)
    if ((x-cx)/95)**2+((y-cy)/92)**2<.95:d.point((x,y),fill=rng.choice([9,13,20,32]))
# cratered disk: Mercury, not a generic glowing planet
craters=[(rng.uniform(-1,1),rng.uniform(-1,1),rng.uniform(.045,.27)) for _ in range(48)]
R=19
for y in range(cy-R,cy+R+1):
    for x in range(cx-R,cx+R+1):
        u=(x-cx)/R;v=(y-cy)/R;s=u*u+v*v
        if s>1:continue
        z=math.sqrt(1-s);light=max(.08,.66*z-.57*u-.40*v)
        h=.65+.13*math.sin(u*24+v*14)+.08*math.cos(v*37-u*18)+rng.uniform(-.13,.13)
        for a,b,r in craters:
            k=math.hypot(u-a,v-b)/r
            if k<1:h-=.17*(1-k*k)
            elif k<1.25:h+=.15*(1-(k-1)/.25)
        d.point((x,y),fill=int(max(0,min(255,light*h*255+19))))
# Bayer dither and subtle outer vignette, preserving sharp pixels
bayer=[[0,8,2,10],[12,4,14,6],[3,11,1,9],[15,7,13,5]]
px=im.load()
for y in range(H):
    for x in range(W):
        vignette=max(.22,1-.64*((x-cx)/cx)**4-.28*((y-cy)/cy)**4)
        val=px[x,y]*vignette
        if val and math.hypot(x-cx,y-cy)>R+1:val+=rng.uniform(-12,12)
        band=max(0,min(7,val/32));lo=int(band);q=lo+(band-lo>bayer[y%4][x%4]/16)
        px[x,y]=min(255,q*32)
im.save(Path(__file__).with_name('mercury-cockpit.png'))
# Export the foreground and planet independently for the animated flight sequence.
planet=im.crop((cx-R,cy-R,cx+R+1,cy+R+1)).convert('RGBA')
alpha=Image.new('L',planet.size,0)
ImageDraw.Draw(alpha).ellipse((0,0,2*R,2*R),fill=255)
planet.putalpha(alpha)
planet.save(Path(__file__).with_name('mercury-orbit.png'))
ImageDraw.Draw(im).ellipse((cx-R-1,cy-R-1,cx+R+1,cy+R+1),fill=0)
im.save(Path(__file__).with_name('mercury-cockpit-frame.png'))
