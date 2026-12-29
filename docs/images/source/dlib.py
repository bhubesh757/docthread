import cairosvg, html
INK='#2d3142'; SOFT='#5a6580'; PAPER='#f7f7f5'
PAL={
 'client':('#5a6580','#ffffff'),
 'api':('#2e5aa8','#e9effa'),
 'ai':('#bf4520','#fcede7'),
 'data':('#2f7a4f','#e7f3eb'),
 'ops':('#6b4fa0','#f0ebf8'),
 'ext':('#7a8296','#ffffff'),
 'sec':('#a3233a','#fbe9ec'),
 'llm':('#1f7a80','#e3f3f4'),
 'human':('#9a6400','#fff3d6'),
}
LEGEND=[('client','Users and triggers'),('api','Control plane'),('ai','Agents and orchestration'),('data','Knowledge, memory, data'),('llm','Model gateway'),('sec','Guardrails and safety'),('human','Human in the loop'),('ops','Evals and observability'),('ext','External')]
def esc(s): return html.escape(str(s),quote=True)
class D:
    def __init__(s,w,h,title,sub):
        s.w,s.h=w,h; s.back=[]; s.mid=[]; s.front=[]; s.n={}
        s.front.append(f"<text x='40' y='58' font-family='Inter' font-weight='700' font-size='32' fill='{INK}'>{esc(title)}</text>")
        s.front.append(f"<text x='40' y='88' font-family='Inter' font-size='16' fill='{SOFT}'>{esc(sub)}</text>")
    def zone(s,x,y,w,h,label,c):
        st,ti=PAL[c]
        s.back.append(f"<rect x='{x}' y='{y}' width='{w}' height='{h}' rx='10' fill='{ti}' fill-opacity='0.45' stroke='{st}' stroke-opacity='0.55' stroke-width='1.2' stroke-dasharray='{'6,4' if c=='ext' else 'none'}'/>")
        s.back.append(f"<text x='{x+14}' y='{y+22}' font-family='DejaVu Sans Mono' font-size='12' font-weight='bold' letter-spacing='1' fill='{st}'>{esc(label.upper())}</text>")
    def node(s,id,x,y,w,h,name,sub='',c='api',tag=None,focal=False,align='left'):
        st,ti=PAL[c]; s.n[id]=(x,y,w,h)
        dash="stroke-dasharray='6,4'" if c=='ext' else ''
        sw=2.6 if focal else 1.6
        s.mid.append(f"<rect x='{x}' y='{y}' width='{w}' height='{h}' rx='8' fill='{ti if c!='ext' else '#ffffff'}' stroke='{st}' stroke-width='{sw}' {dash}/>")
        lines=sub.split('\n') if sub else []
        if align=='center':
            tot=22+len(lines)*17; ty=y+(h-tot)/2+17
            s.mid.append(f"<text x='{x+w/2}' y='{ty}' text-anchor='middle' font-family='Inter' font-weight='700' font-size='16' fill='{INK}'>{esc(name)}</text>")
            for i,l in enumerate(lines):
                s.mid.append(f"<text x='{x+w/2}' y='{ty+22+i*17}' text-anchor='middle' font-family='DejaVu Sans Mono' font-size='12' fill='{SOFT}'>{esc(l)}</text>")
        else:
            s.mid.append(f"<text x='{x+14}' y='{y+27}' font-family='Inter' font-weight='700' font-size='16' fill='{INK}'>{esc(name)}</text>")
            for i,l in enumerate(lines):
                s.mid.append(f"<text x='{x+14}' y='{y+48+i*17}' font-family='DejaVu Sans Mono' font-size='12' fill='{SOFT}'>{esc(l)}</text>")
        if tag:
            tw=len(tag)*7.4+12
            s.mid.append(f"<rect x='{x+w-tw-8}' y='{y+9}' width='{tw}' height='18' rx='2' fill='{st}'/>")
            s.mid.append(f"<text x='{x+w-tw/2-8}' y='{y+22}' text-anchor='middle' font-family='DejaVu Sans Mono' font-size='11' font-weight='bold' fill='#ffffff'>{esc(tag)}</text>")
    def port(s,id,side,f=0.5):
        x,y,w,h=s.n[id]
        return {'l':(x,y+h*f),'r':(x+w,y+h*f),'t':(x+w*f,y),'b':(x+w*f,y+h)}[side]
    def link(s,a,b,sa='r',sb='l',fa=0.5,fb=0.5,label=None,c='client',dashed=False,via=None,lpos=None,head=True,width=1.6):
        p1=s.port(a,sa,fa); p2=s.port(b,sb,fb)
        if via is not None: pts=[p1]+via+[p2]
        elif p1[0]==p2[0] or p1[1]==p2[1]: pts=[p1,p2]
        elif sa in 'lr' and sb in 'lr':
            mx=(p1[0]+p2[0])/2; pts=[p1,(mx,p1[1]),(mx,p2[1]),p2]
        elif sa in 'tb' and sb in 'tb':
            my=(p1[1]+p2[1])/2; pts=[p1,(p1[0],my),(p2[0],my),p2]
        elif sa in 'lr': pts=[p1,(p2[0],p1[1]),p2]
        else: pts=[p1,(p1[0],p2[1]),p2]
        s.path(pts,label,c,dashed,lpos,head,width)
    def path(s,pts,label=None,c='client',dashed=False,lpos=None,head=True,width=1.6):
        st=PAL[c][0] if c in PAL else c
        d='M'+' L'.join(f'{x},{y}' for x,y in pts)
        mk=f"marker-end='url(#h_{c})'" if head else ''
        s.back.append(f"<path d='{d}' fill='none' stroke='{st}' stroke-width='{width}' stroke-linejoin='round' {'stroke-dasharray=\"6,4\"' if dashed else ''} {mk}/>")
        if label:
            if lpos is None:
                best=max(range(len(pts)-1),key=lambda i:abs(pts[i][0]-pts[i+1][0])+abs(pts[i][1]-pts[i+1][1]))
                (x1,y1),(x2,y2)=pts[best],pts[best+1]
                lx,ly=(x1+x2)/2,(y1+y2)/2
                if y1==y2: ly-=13
                else: lx+=8+len(label)*3.4
            else: lx,ly=lpos
            tw=len(label)*6.9+10
            s.front.append(f"<rect x='{lx-tw/2}' y='{ly-10}' width='{tw}' height='18' rx='3' fill='{PAPER}' fill-opacity='0.95'/>")
            s.front.append(f"<text x='{lx}' y='{ly+3.5}' text-anchor='middle' font-family='DejaVu Sans Mono' font-size='11' fill='{st}'>{esc(label)}</text>")
    def text(s,x,y,t,size=14,c=INK,bold=False,mono=False,anchor='start',italic=False):
        fam='DejaVu Sans Mono' if mono else 'Inter'
        for i,l in enumerate(t.split('\n')):
            s.front.append(f"<text x='{x}' y='{y+i*size*1.35}' text-anchor='{anchor}' font-family='{fam}' font-size='{size}' {'font-weight=\"700\"' if bold else ''} {'font-style=\"italic\"' if italic else ''} fill='{c}'>{esc(l)}</text>")
    def badge(s,x,y,n,c='ai'):
        st=PAL[c][0]
        s.front.append(f"<circle cx='{x}' cy='{y}' r='11' fill='{st}'/><text x='{x}' y='{y+4}' text-anchor='middle' font-family='Inter' font-weight='700' font-size='12' fill='#fff'>{n}</text>")
    def note(s,x,y,w,t,c='ai'):
        st,ti=PAL[c]; lines=t.split('\n'); h=20+len(lines)*18
        s.mid.append(f"<rect x='{x}' y='{y}' width='{w}' height='{h}' rx='4' fill='#fffdf5' stroke='{st}' stroke-width='1' stroke-dasharray='3,3'/>")
        for i,l in enumerate(lines):
            s.mid.append(f"<text x='{x+12}' y='{y+24+i*18}' font-family='Inter' font-size='13' font-style='italic' fill='{INK}'>{esc(l)}</text>")
    def legend(s,y=None,items=LEGEND):
        y=y or s.h-36; x=40
        for c,l in items:
            st,ti=PAL[c]
            s.front.append(f"<rect x='{x}' y='{y-12}' width='22' height='14' rx='3' fill='{ti if c!='ext' else '#fff'}' stroke='{st}' stroke-width='1.6' {'stroke-dasharray=\"4,3\"' if c=='ext' else ''}/>")
            s.front.append(f"<text x='{x+30}' y='{y}' font-family='Inter' font-size='13' fill='{INK}'>{esc(l)}</text>")
            x+=30+len(l)*7.2+28
    def save(s,name):
        defs=''.join(f"<marker id='h_{k}' viewBox='0 0 10 10' refX='9' refY='5' markerWidth='8' markerHeight='8' orient='auto-start-reverse'><path d='M0,1 L9,5 L0,9 z' fill='{v[0]}'/></marker>" for k,v in PAL.items())
        svg=f"<svg xmlns='http://www.w3.org/2000/svg' width='{s.w}' height='{s.h}' viewBox='0 0 {s.w} {s.h}'><defs>{defs}</defs><rect width='100%' height='100%' fill='{PAPER}'/>"+''.join(s.back+s.mid+s.front)+"</svg>"
        open(name+'.svg','w').write(svg)
        cairosvg.svg2png(bytestring=svg.encode(),write_to=name+'.png',output_width=s.w*1.5)
