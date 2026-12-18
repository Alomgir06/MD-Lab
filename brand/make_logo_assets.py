import sys, numpy as np
from PIL import Image
src=Image.open(sys.argv[1]).convert('RGBA'); out=sys.argv[2]
a=np.array(src)
def trim(im,pad=0):
    bb=Image.fromarray((np.array(im)[...,3]>8).astype('uint8')*255).getbbox()
    l,t,r,b=bb; return im.crop((max(l-pad,0),max(t-pad,0),min(r+pad,im.width),min(b+pad,im.height)))
full=trim(src,4)
mark=trim(src.crop((40,220,740,720)),2)
word=trim(src.crop((780,360,1490,530)),2)      # "MD Lab"
sub=trim(src.crop((780,530,1490,585)),2)       # Molecular Dynamics Laboratory
print('full',full.size,'mark',mark.size,'word',word.size,'sub',sub.size)
def white(im):  # navy text -> white, for dark backgrounds
    x=np.array(im).astype(float); r,g,b,al=x[...,0],x[...,1],x[...,2],x[...,3]
    lum=0.2126*r+0.7152*g+0.0722*b
    navy=(lum<70)&(b<120)&(r<40)
    t=np.clip((70-lum)/40,0,1)*navy
    for i in range(3): x[...,i]=x[...,i]*(1-t)+245*t
    return Image.fromarray(x.astype('uint8'))
def lockup(dark=False, H=240, with_sub=False):
    m=mark.resize((round(mark.width*H/mark.height),H),Image.LANCZOS)
    wh=round(H*0.40); w=word.resize((round(word.width*wh/word.height),wh),Image.LANCZOS)
    parts=[w]; 
    if with_sub:
        sh=round(H*0.13); s=sub.resize((round(sub.width*sh/sub.height),sh),Image.LANCZOS); parts.append(s)
    if dark: m,parts=white(m),[white(p) for p in parts]
    gap=round(H*0.10); tw=max(p.width for p in parts); th=sum(p.height for p in parts)+ (round(H*0.06) if with_sub else 0)
    W=m.width+gap+tw; can=Image.new('RGBA',(W,H),(0,0,0,0)); can.alpha_composite(m,(0,0))
    y=(H-th)//2+round(H*0.03)
    for p in parts: can.alpha_composite(p,(m.width+gap,y)); y+=p.height+round(H*0.06)
    return trim(can,2)
lockup(False,160).save(f'{out}/mdlab-logo.png',optimize=True)
lockup(True,160).save(f'{out}/mdlab-logo-white.png',optimize=True)
lockup(False,240,True).save(f'{out}/mdlab-logo-lg.png',optimize=True)
f=full.copy(); f.thumbnail((1000,1000),Image.LANCZOS); f.save(f'{out}/mdlab-logo-full.png',optimize=True)
fw=white(full); fw.thumbnail((1000,1000),Image.LANCZOS); fw.save(f'{out}/mdlab-logo-full-white.png',optimize=True)
# square mark for icons
s=max(mark.size); sq=Image.new('RGBA',(s,s),(0,0,0,0)); sq.alpha_composite(mark,((s-mark.width)//2,(s-mark.height)//2))
sq.resize((96,96),Image.LANCZOS).save(f'{out}/mdlab-mark.png',optimize=True)
for n in (32,192,512): sq.resize((n,n),Image.LANCZOS).save(f'{out}/icon-{n}.png',optimize=True)
bg=Image.new('RGBA',(180,180),(255,255,255,255)); m2=sq.resize((156,156),Image.LANCZOS); bg.alpha_composite(m2,(12,12)); bg.convert('RGB').save(f'{out}/apple-touch-icon.png',optimize=True)
sq.resize((64,64),Image.LANCZOS).save(f'{out}/favicon.ico',sizes=[(16,16),(32,32),(48,48),(64,64)])
# social preview 1200x630
og=Image.new('RGBA',(1200,630),(255,255,255,255))
g=np.zeros((630,1200,4),'uint8'); yy,xx=np.mgrid[0:630,0:1200]
d=np.sqrt(((xx-1050)/700)**2+((yy-80)/420)**2); al=(np.clip(1-d,0,1)**2*60).astype('uint8')
g[...,0],g[...,1],g[...,2],g[...,3]=6,182,212,al; og.alpha_composite(Image.fromarray(g))
L=lockup(False,250,True); L.thumbnail((980,330),Image.LANCZOS); og.alpha_composite(L,((1200-L.width)//2,170))
from PIL import ImageDraw, ImageFont
dr=ImageDraw.Draw(og)
try: ft=ImageFont.truetype('/usr/share/fonts/opentype/inter/Inter-Medium.otf',30)
except Exception: ft=None
t='From Molecular Simulation to Scientific Discovery.'
w=dr.textlength(t,font=ft); dr.text(((1200-w)/2,470),t,fill=(16,36,58),font=ft)
og.convert('RGB').save(f'{out}/og-image.png',optimize=True)
