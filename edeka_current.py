import io,json,re,unicodedata,subprocess
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo
import requests
from pypdf import PdfReader
import fitz
from PIL import Image
from lxml import html
from urllib.parse import urlparse

OUT=Path('data/offers.json'); TZ=ZoneInfo('Europe/Berlin')
IMG_ROOT=Path('data/edeka-images')
HEAD={'User-Agent':'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/140 Safari/537.36'}
MARKETS={
 'EDEKA_BUCH':{'name':'EDEKA Buch Hofheim','market':'https://www.edeka.de/maerkte/046253/','pdf':'https://blaetterkatalog.edeka.de/SUEDWEST/MG_328_ED_ABH/blaetterkatalog/pdf/complete.pdf'},
 'EDEKA_HALLER':{'name':'E center Haller Raunheim','market':'https://www.edeka.de/maerkte/042385/','pdf':'https://blaetterkatalog.edeka.de/SUEDWEST/MG_328_EC_Raunheim/blaetterkatalog/pdf/complete.pdf'}
}
def slug(s):
 s=unicodedata.normalize('NFKD',s).encode('ascii','ignore').decode().lower(); return re.sub(r'[^a-z0-9]+','-',s).strip('-')[:110]
def clean(s): return re.sub(r'\s+',' ',(s or '').replace('\xa0',' ').replace('­','')).strip(' |:;,.–-')
def parse_period(text):
 # Preserve explicit start/end years. Infer the previous year only if the
 # first year is omitted and the start month/day follows the end month/day.
 pattern=r'(\d{1,2})\.\s*(\d{1,2})\.\s*(?:(\d{4})\s*)?(?:bis(?:\s+zum)?|[–—−-])\s*(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4})'
 for m in re.finditer(pattern,text,re.I):
  d1,m1,y1,d2,m2,y2=m.groups()
  try:
   end=date(int(y2),int(m2),int(d2))
   start=date(int(y1) if y1 else end.year-((int(m1),int(d1))>(end.month,end.day)),int(m1),int(d1))
   if 0<=(end-start).days<=14:return start.isoformat(),end.isoformat()
  except ValueError:continue
 return None

def require_current(period):
 today=datetime.now(TZ).date().isoformat()
 if not period or not period[0]<=today<=period[1]:
  raise RuntimeError(f'Kein aktueller gültiger Angebotszeitraum: {period}')

def parse_market_html(raw,meta):
 root=html.fromstring(raw,parser=html.HTMLParser(encoding="utf-8"))
 heading=next((h for h in root.xpath('//h2') if 'Angebote der Woche bei' in h.text_content()),None)
 expected=meta['name'].rsplit(' ',1)[0]
 if heading is None or expected.casefold() not in heading.text_content().casefold():
  raise RuntimeError('Markt auf Angebotsseite nicht bestätigt')
 text=' '.join(root.text_content().split())
 m=re.search(r'Gültig vom\s+(\d{1,2}\.\d{1,2}\.\d{4}\s+bis zum\s+\d{1,2}\.\d{1,2}\.\d{4})',text,re.I)
 period=parse_period(m.group(1)) if m else None
 require_current(period)
 # Only the market-specific cards, not the nationwide hero or dialog copies.
 cards=root.xpath('//li[starts-with(@id,"filter-results-item-")]/article')
 offers={}
 for card in cards:
  heads=card.xpath('.//h4')
  if len(heads)!=1:continue
  name=clean(re.sub(r'^\s*Angebot:\s*','',heads[0].text_content()))
  if not name:continue
  price_labels=[' '.join(t.text_content().split()) for t in card.xpath('.//span[contains(concat(" ",normalize-space(@class)," ")," sr-only ")]')]
  prices={float(m.group(1).replace(',','.')) for t in price_labels for m in [re.match(r'(?:Festpreis|Rabattierter Preis) von\s+(\d{1,4}[.,]\d{2})\s*€',t,re.I)] if m}
  # App-only and PAYBACK-only deals have no unconditional cash price.
  if len(prices)!=1:continue
  price=prices.pop()
  if not 0<price<=9999:continue
  qty=clean(' '.join(t.text_content() for t in card.xpath('.//p')))
  images=card.xpath('.//img/@src')
  image=next((u for u in images if urlparse(u).scheme=='https' and urlparse(u).hostname=='offer-images.api.edeka'),'')
  key=slug(name)
  if not key:continue
  offer={'name':name,'quantity':qty,'price':price,'image':image}
  if key in offers and offers[key]['price']!=price:
   # Different packs with the same title must not overwrite one another.
   key=slug(name+' '+qty)
   offer['name']=clean(name+' '+qty)
  if key and key not in offers:offers[key]=offer
 if len(offers)<25:raise RuntimeError(f'Nur {len(offers)} reguläre Marktangebote aus {len(cards)} Karten')
 return list(offers.values()),period,len(cards)

def parse_market(store,meta):
 url=meta['market'].rstrip('/')+'/angebote/'
 result=subprocess.run(['curl','--fail','--silent','--show-error','--location','--max-time','60','--write-out','\n%{url_effective}',url],check=True,capture_output=True,timeout=65)
 raw,effective=result.stdout.rsplit(b'\n',1);effective=effective.decode('ascii')
 if urlparse(effective).hostname not in ('www.edeka.de','edeka.de') or urlparse(effective).path.rstrip('/')!=urlparse(url).path.rstrip('/'):
  raise RuntimeError(f'Unerwartete Weiterleitung: {effective}')
 offers,period,cards=parse_market_html(raw,meta)
 print(store,'Marktseite:',len(offers),'reguläre Angebote aus',cards,'Karten; Zeitraum',period)
 return offers,period,url

def normalized_history_fields(quantity,price):
 q=(quantity or '').lower().replace(',','.')
 m=re.search(r'\b(1|100)\s*(kg|g|l|ml)\s*=\s*(\d+(?:\.\d+)?)',q)
 if m:
  amount=float(m.group(1));unit=m.group(2);value=float(m.group(3))
  if amount==1 and unit in ('kg','l'):return {'normalized_price':round(value,4),'normalized_unit':unit}
  if amount==100 and unit=='g':return {'normalized_price':round(value*10,4),'normalized_unit':'kg'}
  if amount==100 and unit=='ml':return {'normalized_price':round(value*10,4),'normalized_unit':'l'}
 if re.search(r'\d+(?:\.\d+)?\s*[-–]\s*\d+(?:\.\d+)?\s*(?:kg|g|l|ml)\b',q):return {}
 m=re.search(r'\b(\d+)\s*[x×]\s*(\d+(?:\.\d+)?)\s*[- ]?(kg|g|l|ml)\b',q)
 if m:
  count=float(m.group(1));amount=float(m.group(2));unit=m.group(3);total=count*amount*(1000 if unit in ('kg','l') else 1)
  if total>0:return {'normalized_price':round(float(price)*1000/total,4),'normalized_unit':'kg' if unit in ('kg','g') else 'l'}
 m=re.search(r'\bje\s+(\d+(?:\.\d+)?)\s*[- ]?(kg|g|l|ml)\b',q)
 if not m:m=re.search(r'\b(\d+(?:\.\d+)?)\s*[- ]?(kg|g|l|ml)\b',q)
 if m:
  amount=float(m.group(1));unit=m.group(2);total=amount*(1000 if unit in ('kg','l') else 1)
  if total>0:return {'normalized_price':round(float(price)*1000/total,4),'normalized_unit':'kg' if unit in ('kg','g') else 'l'}
 m=re.search(r'\b(?:je\s+)?(\d+)\s*[- ]?(?:st\.?|stück)\b',q)
 if m and int(m.group(1))>0:return {'normalized_price':round(float(price)/int(m.group(1)),4),'normalized_unit':'Stück'}
 return {}

def history_observation(obs_date,price,quantity):
 obs={'date':obs_date,'price':price,'quantity':quantity or ''}
 obs.update(normalized_history_fields(quantity,price))
 return obs

def fragments(page):
 out=[]
 def visitor(text,cm,tm,font_dict,font_size):
  t=clean((text or '').replace('\n',' '))
  if t:out.append({'x':float(tm[4]),'y':float(tm[5]),'t':t})
 page.extract_text(visitor_text=visitor);return out
def near(fr,p,dx,lo,hi,pred):return [q for q in fr if abs(q['x']-p['x'])<=dx and lo<=q['y']-p['y']<=hi and pred(q['t'])]
def product_text(fr,p):
 # For AKTION/TIPP cards the large price sits at the right edge of the product block.
 cand=[q for q in fr if p['x']-365<=q['x']<=p['x']+35 and 8<=q['y']-p['y']<=105 and re.search(r'[A-Za-zÄÖÜäöüß]',q['t'])]
 noise=('aktion','tipp','uvp','protein','bis zu','pro 100','rabatt','app','preis')
 cand=[q for q in cand if not any(n in q['t'].casefold() for n in noise)]
 rows=[]
 for q in sorted(cand,key=lambda z:(-z['y'],z['x'])):
  row=next((r for r in rows if abs(r['y']-q['y'])<5),None)
  if row is None:row={'y':q['y'],'parts':[]};rows.append(row)
  row['parts'].append(q)
 lines=[]
 for r in sorted(rows,key=lambda z:-z['y'])[:3]:
  line=clean(' '.join(q['t'] for q in sorted(r['parts'],key=lambda z:z['x'])))
  if line:lines.append(line)
 if not lines:return '',''
 name=re.sub(r'^[¹²³*]+','',clean(' '.join(lines[:2]))).strip();qty=clean(lines[2]) if len(lines)>2 else ''
 return name[:170],qty
def parse_page(page,page_no):
 fr=fragments(page);out=[];seen=set();pw=float(page.mediabox.width);ph=float(page.mediabox.height)
 for p in fr:
  if not re.fullmatch(r'\d{1,3}[.,]\d{2}',p['t']):continue
  price=float(p['t'].replace(',','.'))
  if not .09<=price<=199.99:continue
  # Only explicit AKTION/TIPP cards are imported automatically. Discount/app cards on
  # the cover use more complex typography and are not guessed.
  marker=near(fr,p,95,75,135,lambda t:'aktion' in t.casefold() or 'tipp' in t.casefold())
  if not marker:continue
  if near(fr,p,100,-35,35,lambda t:'uvp' in t.casefold()):continue
  name,qty=product_text(fr,p)
  if len(name)<4:continue
  k=(slug(name),price)
  if k in seen:continue
  seen.add(k);out.append({'name':name,'quantity':qty,'price':price,'page':page_no,'x':p['x'],'y':p['y'],'pw':pw,'ph':ph})
 return out

def crop_rect(o):
 # Coordinates in pypdf use a bottom-left origin. The offer price is near the right
 # edge of an offer tile; this box includes product photo, title and price without
 # taking the whole leaflet page.
 x=float(o['x']);y=float(o['y']);pw=float(o['pw']);ph=float(o['ph'])
 left=max(0.0,x-430);right=min(pw,x+125)
 bottom=max(0.0,y-145);top=min(ph,y+255)
 return left,bottom,right,top

def render_offer_images(store,pdf_bytes,offers):
 folder=IMG_ROOT/store.lower();folder.mkdir(parents=True,exist_ok=True)
 # Retain previously referenced archive images; only replace a matching crop.
 doc=fitz.open(stream=pdf_bytes,filetype='pdf');made=0
 for o in offers:
  if not all(k in o for k in ('page','x','y','pw','ph')) or not o.get('page'):continue
  try:
   page=doc[int(o['page'])-1];left,bottom,right,top=crop_rect(o)
   sx=page.rect.width/float(o['pw']);sy=page.rect.height/float(o['ph'])
   clip=fitz.Rect(left*sx,(float(o['ph'])-top)*sy,right*sx,(float(o['ph'])-bottom)*sy)
   clip=clip & page.rect
   if clip.width<80 or clip.height<80:continue
   pix=page.get_pixmap(matrix=fitz.Matrix(1.15,1.15),clip=clip,alpha=False)
   img=Image.open(io.BytesIO(pix.tobytes('png'))).convert('RGB');img.thumbnail((520,380),Image.Resampling.LANCZOS)
   pid=store.lower()+'-'+slug(o['name']);path=folder/(pid+'.jpg')
   img.save(path,'JPEG',quality=80,optimize=True)
   o['image']='./'+path.as_posix();made+=1
  except Exception as e:
   print('BILD FEHLER',store,o.get('page'),o.get('name'),e)
 doc.close();return made

def parse_pdf(store,meta):
 r=requests.get(meta['pdf'],headers=HEAD,timeout=90);r.raise_for_status();pdf_bytes=r.content;reader=PdfReader(io.BytesIO(pdf_bytes))
 if len(reader.pages)<10:raise RuntimeError('zu wenige PDF-Seiten')
 period=parse_period('\n'.join((p.extract_text() or '') for p in reader.pages[:3]))
 require_current(period)
 found=[]
 for i,p in enumerate(reader.pages,1):found.extend(parse_page(p,i))
 merged={}
 for o in found:
  k=slug(o['name'])
  if k and k not in merged:merged[k]=o
 offers=list(merged.values())
 if len(offers)<25:raise RuntimeError(f'nur {len(offers)} sicher erkannte Angebote')
 image_count=render_offer_images(store,pdf_bytes,offers)
 return offers,period,len(reader.pages),image_count

def dedupe(hist):
 out=[];seen=set()
 for h in sorted(hist,key=lambda x:(x.get('date',''),x.get('price',0))):
  k=(h.get('date'),h.get('price'),h.get('quantity',''))
  if k not in seen:seen.add(k);out.append(h)
 return out
def apply_store(data,store,meta,offers,period,mode,pages=None,image_count=0,source=None):
 require_current(period);today=datetime.now(TZ).date().isoformat();vf,vu=period;current=True;merged={p.get('id'):p for p in data.get('products',[]) if p.get('id')}
 for p in merged.values():
  if p.get('store')==store:p['active']=False
 if current:
  for o in offers:
   pid=store.lower()+'-'+slug(o['name']);p=merged.get(pid) or {'id':pid,'name':o['name'],'brand':'','quantity':o.get('quantity',''),'category':'Markt-Angebot','image':'','store':store,'history':[]}
   if p.get('valid_from')!=vf or p.get('valid_until')!=vu or not p.get('last_seen'):p['last_seen']=today
   p.update({'name':o['name'],'quantity':o.get('quantity',''),'category':'Markt-Angebot','image':o.get('image') or p.get('image',''),'store':store,'active':True,'valid_from':vf,'valid_until':vu})
   if o.get('page'):p['source_page']=o['page']
   else:p.pop('source_page',None)
   hist=[h for h in p.get('history',[]) if h.get('date')!=vf];hist.append(history_observation(vf,o['price'],o.get('quantity','')));p['history']=dedupe(hist);merged[pid]=p
 data['products']=list(merged.values())
 v={'valid_from':vf,'valid_until':vu,'source':source or meta['pdf'],'mode':mode,'images':image_count}
 if pages:v['pages']=pages
 data.setdefault('validity',{})[store]=v;data.setdefault('sources',{})[store]=source or meta['pdf'];data.setdefault('last_import_count',{})[store]=len(offers) if current else 0
 return len(offers) if current else 0
def expire_invalid_store(data,store,today):
 # If both live sources fail, retain history but never advertise expired prices.
 v=data.get('validity',{}).get(store,{})
 try:
  start=date.fromisoformat(v['valid_from']);end=date.fromisoformat(v['valid_until'])
  if start<=today<=end:return
 except (KeyError,ValueError,TypeError):pass
 for p in data.get('products',[]):
  if p.get('store')==store:p['active']=False
 data.setdefault('last_import_count',{})[store]=0

def main():
 data=json.loads(OUT.read_text(encoding='utf-8')) if OUT.exists() else {'products':[]}
 before=json.dumps(data,sort_keys=True,ensure_ascii=False)
 errors=[]; counts={}
 for store,meta in MARKETS.items():
  try:
   try:
    offers,period,source=parse_market(store,meta)
    mode='official_market_html';pages=None;image_count=sum(bool(o.get('image')) for o in offers)
   except Exception as e:
    print(store,'Marktseite fehlgeschlagen:',e,'-> offizieller PDF-Prospekt')
    offers,period,pages,image_count=parse_pdf(store,meta)
    source=meta['pdf'];mode='official_leaflet_pdf_strong_pairs_with_images'
   if len({slug(o['name']) for o in offers})!=len(offers) or len(offers)<25:raise RuntimeError('Angebotsliste nicht eindeutig oder unvollständig')
   counts[store]=apply_store(data,store,meta,offers,period,mode,pages,image_count,source)
   active=[p for p in data['products'] if p.get('store')==store and p.get('active')]
   if len(active)!=counts[store] or len(active)<25:raise RuntimeError(f'Plausibilitätsprüfung: {len(active)} aktive Angebote')
   print('CHECK',store,'aktiv',len(active),'Zeitraum',*period,'Bilder',image_count,'Quelle',source,'OK')
  except Exception as e:
   expire_invalid_store(data,store,datetime.now(TZ).date())
   errors.append(f'{store}: {e}')
   print('IMPORT FEHLER',errors[-1])
 data.setdefault('last_import_count',{})['total']=sum(v for k,v in data.get('last_import_count',{}).items() if k!='total' and isinstance(v,int))
 data['active_offer_count']=sum(1 for p in data['products'] if p.get('active') is True)
 if json.dumps(data,sort_keys=True,ensure_ascii=False)!=before:
  data['updated_at']=datetime.now(TZ).isoformat(timespec='seconds')
  OUT.parent.mkdir(parents=True,exist_ok=True)
  tmp=OUT.with_suffix('.tmp');tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf-8');tmp.replace(OUT)
 print('EDEKA aktiv:',counts,'Gesamt aktiv:',data['active_offer_count'])
 if errors:raise RuntimeError('; '.join(errors))
if __name__=='__main__':main()
