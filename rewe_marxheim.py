"""Market-specific REWE offers, using the same public tile endpoint as REWE.de."""
import json
import re
import subprocess
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo
from lxml import html
from crawler_pages import history_observation, upsert_history

STORE='REWE_MARXHEIM'
MARKET_ID='240254'
SOURCE='https://www.rewe.de/angebote/hofheim-a-t-marxheim/240254/rewe-ahornstrasse-9/'
MARKET_PAGE='https://www.rewe.de/marktseite/hofheim-a-t-marxheim/240254/rewe-markt-ahornstrasse-9/'
TILE_API='https://www.rewe.de/api/frontend-includes'
OUT=Path('data/offers.json')
SNAPSHOT=Path('data/rewe-marxheim-verified.json')
TZ=ZoneInfo('Europe/Berlin')
MIN_OFFERS=25


def clean(text):
    return ' '.join(text.split())


def tree(raw):
    return html.fromstring(raw, parser=html.HTMLParser(encoding='utf-8'))


def official_week(week, market_text, today):
    m=re.fullmatch(r'(\d{4})/(\d{1,2})',week)
    if not m:
        raise ValueError(f'Ungültige REWE Kalenderwoche: {week}')
    start=date.fromisocalendar(int(m[1]),int(m[2]),1)
    end_match=re.search(r'Gültig diese Woche bis\s+\w+,\s*(\d{1,2}\.\d{1,2}\.\d{4})',market_text,re.I)
    if not end_match:
        raise ValueError('Offizielles Angebotsende fehlt')
    end=datetime.strptime(end_match[1],'%d.%m.%Y').date()
    if not start<=today<=end<=start+timedelta(days=6):
        raise ValueError(f'Kein aktueller, konsistenter Zeitraum: {start} bis {end}')
    return start.isoformat(),end.isoformat()


def market_confirmed(root):
    for script in root.xpath('//script[@type="application/ld+json"]'):
        try:
            obj=json.loads(script.text or '')
        except ValueError:
            continue
        if not isinstance(obj,dict):
            continue
        addr=obj.get('address',{})
        if addr.get('streetAddress')=='Ahornstraße 9' and addr.get('postalCode')=='65719' and 'Marxheim' in addr.get('addressLocality',''):
            return True
    return False


def curl(url,payload=None):
    cmd=['curl','--fail','--silent','--show-error','--location','--max-time','45','--write-out','\n%{url_effective}',url]
    raw_input=None
    if payload is not None:
        cmd+=['--header','Accept: application/json','--header','Content-Type: application/json','--header','Rd-Client-Href: '+SOURCE,'--data-binary','@-']
        raw_input=json.dumps(payload).encode('utf-8')
    result=subprocess.run(cmd,input=raw_input,capture_output=True,timeout=50)
    if result.returncode:
        raise RuntimeError(f'Offizieller Abruf fehlgeschlagen: {result.stderr.decode("utf-8",errors="replace")}')
    body,effective=result.stdout.rsplit(b'\n',1)
    target=urlparse(effective.decode('ascii'))
    if target.scheme!='https' or target.hostname!='www.rewe.de':
        raise RuntimeError(f'Unerwartete Weiterleitung: {target.geturl()}')
    return body,target


def fetch_page(url):
    body,target=curl(url)
    if MARKET_ID not in target.path.split('/'):
        raise RuntimeError(f'Unerwartete Marktseite: {target.geturl()}')
    return tree(body)

def collect_listings(root):
    if not market_confirmed(root):
        raise ValueError('REWE Marxheim nicht anhand der Marktadresse bestätigt')
    records={}
    for x in root.xpath('//*[@data-testid="sos-offer-span"]'):
        if x.get('data-offer-wwident')!=MARKET_ID:
            raise ValueError('Fremde Markt-ID in Angebotsliste')
        nan=x.get('data-offer-nan','')
        week=x.get('data-offer-week','')
        if not re.fullmatch(r'\d+',nan):
            continue
        if nan in records and records[nan]['week']!=week:
            raise ValueError('Mehrere Wochen für dieselbe Angebotsnummer')
        records.setdefault(nan,{'week':week,'category':x.get('data-category',''),'arrow':x.get('data-cross-out-price-arrow-style','false')})
    if len(records)<MIN_OFFERS or len({o['week'] for o in records.values()})!=1:
        raise ValueError('Angebotsliste fehlt, ist zu klein oder enthält mehrere Wochen')
    return records


def parse_tile(raw,nan,week):
    root=tree(raw)
    links=root.xpath('//*[@data-testid="offer-title-link"]')
    if len(links)!=1:
        raise ValueError(f'Angebotstitel fehlt: {nan}')
    link=links[0]
    if (link.get('data-offer-wwident'),link.get('data-offer-week'),link.get('data-offer-nan'))!=(MARKET_ID,week,nan):
        raise ValueError(f'Falscher Markt, Zeitraum oder Artikel: {nan}')
    name=clean(link.text_content())
    prices=root.xpath('//*[contains(concat(" ",normalize-space(@class)," ")," cor-offer-price__tag-price ") or contains(concat(" ",normalize-space(@class)," ")," cor-offer-price-arrow__new ")]')
    if not prices and root.xpath('//*[@data-testid="cor-loyalty-badge"]'):
        return None  # Bonusguthaben alone is not a cash price.
    if len(prices)!=1:
        raise ValueError(f'Kein eindeutiger Aktionspreis: {nan}')
    value=clean(prices[0].text_content())
    if re.fullmatch(r'ab\s+\d{1,4}[,.]\d{2}\s*€',value,re.I):
        return None  # Starting prices are not fixed prices.
    m=re.fullmatch(r'(\d{1,4}[,.]\d{2})\s*€',value)
    if not m or not name:
        raise ValueError(f'Ungültiger Aktionspreis oder Name: {nan}')
    price=float(m[1].replace(',','.'))
    if price<=0:
        raise ValueError(f'Ungültiger Aktionspreis: {nan}')
    qty=clean(' '.join(t.text_content() for t in root.xpath('//*[contains(concat(" ",normalize-space(@class)," ")," cor-offer-information__additional ")]'))).replace(' ,',',')
    imgs=root.xpath('//*[@data-testid="offer-image"]')
    image=(imgs[0].get('data-src') or imgs[0].get('src') or '') if imgs else ''
    if urlparse(image).scheme!='https' or urlparse(image).hostname!='img.rewe-static.de':
        image=''
    return {'id':STORE.lower()+'-'+nan,'name':name,'quantity':qty,'price':price,'image':image}


def fetch_offers():
    today=datetime.now(TZ).date()
    listing=fetch_page(SOURCE)
    records=collect_listings(listing)
    week=next(iter(records.values()))['week']
    market=fetch_page(MARKET_PAGE)
    if not market_confirmed(market):
        raise ValueError('Marktadresse auf Marktseite nicht bestätigt')
    period=official_week(week,clean(market.text_content()),today)
    offers=[]; skipped=0; ids=list(records)
    for start in range(0,len(ids),30):
        chunk=ids[start:start+30]
        payload=[{'id':nan,'namespace':'cor','name':'offer-tile-by-nan','params':
                  {'nan':nan,'wwIdent':MARKET_ID,'week':week,'showDuration':'auto','enableDetailDeeplink':'true','crossOutPriceArrowStyle':records[nan]['arrow']}} for nan in chunk]
        body,target=curl(TILE_API,payload)
        if target.path!='/api/frontend-includes':raise ValueError('Unerwartete Angebotsantwort')
        tiles=json.loads(body)
        if not isinstance(tiles,list) or Counter(x.get('id') for x in tiles)!=Counter(chunk):
            raise ValueError('Unvollständige oder unerwartete Angebotsantwort')
        for x in tiles:
            nan=x['id']
            if 'content' not in x:
                raise ValueError(f'Angebot nicht abrufbar: {nan}')
            offer=parse_tile(x['content'],nan,week)
            if offer is None:skipped+=1
            else:offers.append(offer)
        print(STORE,'Kacheln geladen:',min(start+30,len(ids)),'/',len(ids),flush=True)
    if len(offers)<MIN_OFFERS:
        raise ValueError(f'Zu wenige reguläre Angebote: {len(offers)}')
    print(STORE,'reguläre Angebote',len(offers),'Bonus-/Ab-Angebote ohne Festpreis',skipped,'Zeitraum',period)
    return offers,period


def apply_store(data,offers,period,today,mode='official_rewe_market_tiles'):
    start,end=period
    if not start<=today.isoformat()<=end:
        raise ValueError('Angebote nicht aktuell')
    if len({o['id'] for o in offers})!=len(offers) or any(not o['id'].startswith(STORE.lower()+'-') for o in offers):
        raise ValueError('Angebots-IDs nicht eindeutig')
    by_id={p['id']:p for p in data.get('products',[])}
    for p in by_id.values():
        if p.get('store')==STORE:p['active']=False
    for offer in offers:
        pid=offer['id']
        p=by_id.get(pid,{'id':pid,'store':STORE,'brand':'','history':[]})
        if p.get('store')!=STORE:
            raise ValueError('Artikel-ID gehört zu einem anderen Markt')
        if p.get('valid_from')!=start or not p.get('last_seen'):
            p['last_seen']=today.isoformat()
        p.update(name=offer['name'],quantity=offer['quantity'],category='Markt-Angebot',image=offer['image'] or p.get('image',''),active=True,valid_from=start,valid_until=end)
        p['history']=upsert_history(p['history'],history_observation(start,offer['price'],offer['quantity']))
        by_id[pid]=p
    data['products']=list(by_id.values())
    data.setdefault('sources',{})[STORE]=SOURCE
    data.setdefault('validity',{})[STORE]={'valid_from':start,'valid_until':end,'source':SOURCE,'mode':mode,'checked_at':today.isoformat() if mode=='official_rewe_market_tiles' else None}
    data.setdefault('last_import_count',{})[STORE]=len(offers)


def expire_invalid_store(data,today):
    v=data.get('validity',{}).get(STORE,{})
    try:
        if date.fromisoformat(v['valid_from'])<=today<=date.fromisoformat(v['valid_until']):
            return
    except (KeyError,ValueError,TypeError):
        pass
    for p in data.get('products',[]):
        if p.get('store')==STORE:p['active']=False
    data.setdefault('last_import_count',{})[STORE]=0


def read_verified_snapshot(today,path=SNAPSHOT):
    # A captured live market list is usable ONLY for its explicitly verified week.
    # It never supplies prices for later weeks; the workflow still reports live failures.
    snap=json.loads(path.read_text(encoding='utf-8'))
    period=(snap['valid_from'],snap['valid_until'])
    if snap['market_id']!=MARKET_ID or snap['source']!=SOURCE or not period[0]<=today.isoformat()<=period[1]:
        raise ValueError('Keine aktuell gültige, verifizierte Marktaufnahme')
    offers=snap['offers']
    if len(offers)<MIN_OFFERS or any(not item['id'].startswith(STORE.lower()+'-') for item in offers):
        raise ValueError('Ungültige Marktaufnahme')
    return offers,period


def main():
    data=json.loads(OUT.read_text(encoding='utf-8'))
    before=json.dumps(data,sort_keys=True,ensure_ascii=False)
    today=datetime.now(TZ).date()
    error=None
    try:
        offers,period=fetch_offers()
        apply_store(data,offers,period,today)
        print('CHECK',STORE,'aktiv',len(offers),'Zeitraum',*period,'Bilder',sum(bool(o['image']) for o in offers),'OK')
    except Exception as exc:
        error=exc
        print('Live-Import fehlgeschlagen:',exc)
        try:
            offers,period=read_verified_snapshot(today)
            apply_store(data,offers,period,today,mode='verified_live_snapshot')
            print('CHECK',STORE,'aktuelle verifizierte Marktaufnahme',len(offers),'Zeitraum',*period)
        except Exception as fallback_error:
            print('Keine gültige Marktaufnahme:',fallback_error)
            expire_invalid_store(data,today)
    counts=data.setdefault('last_import_count',{})
    counts['total']=sum(v for k,v in counts.items() if k!='total' and isinstance(v,int))
    data['active_offer_count']=sum(p.get('active') is True for p in data['products'])
    if json.dumps(data,sort_keys=True,ensure_ascii=False)!=before:
        data['updated_at']=datetime.now(TZ).isoformat(timespec='seconds')
        tmp=OUT.with_suffix('.tmp')
        tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        tmp.replace(OUT)
    if error:raise error


if __name__=='__main__':
    main()
