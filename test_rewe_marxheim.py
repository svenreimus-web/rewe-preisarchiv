import unittest
import tempfile,json
from pathlib import Path
from datetime import date
import rewe_marxheim as m

def tile(price='3,29 €',market='240254',week='2026/53',nan='123',bonus=False):
    return f'''<article><div class="cor-offer-price-arrow__old">6,99 €</div>
    {"<div data-testid='cor-loyalty-badge'>0,60 €</div>" if bonus else ""}
    {"<div class='cor-offer-price-arrow__new'>"+price+"</div>" if price is not None else ""}
    <a data-testid="offer-title-link" data-offer-wwident="{market}" data-offer-week="{week}" data-offer-nan="{nan}">Probe</a>
    <span class="cor-offer-information__additional">500 g, (1 kg = 6,58 €)</span>
    <img data-testid="offer-image" data-src="https://img.rewe-static.de/test.png">
    </article>'''

class MarxheimTests(unittest.TestCase):
    def test_year_boundary(self):
        self.assertEqual(m.official_week('2026/53','Gültig diese Woche bis Samstag, 02.01.2027',date(2027,1,1)),('2026-12-28','2027-01-02'))
        with self.assertRaises(ValueError):
            m.official_week('2026/53','Gültig diese Woche bis Samstag, 02.01.2027',date(2027,1,3))
        with self.assertRaises(ValueError):
            m.official_week('2027/01','Gültig diese Woche bis Samstag, 02.01.2027',date(2027,1,1))

    def test_current_price_not_old_or_bonus(self):
        a=m.parse_tile(tile(bonus=True),'123','2026/53')
        self.assertEqual(a['price'],3.29)
        self.assertEqual(a['id'],'rewe_marxheim-123')
        self.assertIsNone(m.parse_tile(tile(price=None,bonus=True),'123','2026/53'))
        self.assertIsNone(m.parse_tile(tile(price='ab 1,99 €'),'123','2026/53'))

    def test_wrong_market_or_week_rejected(self):
        for raw in (tile(market='240367'),tile(week='2027/01'),tile(nan='456')):
            with self.assertRaises(ValueError):m.parse_tile(raw,'123','2026/53')

    def test_snapshot_never_used_for_later_weeks(self):
        with tempfile.TemporaryDirectory() as folder:
            f=Path(folder)/'snapshot.json'
            offers=[{'id':f'rewe_marxheim-{i}'} for i in range(25)]
            f.write_text(json.dumps({'market_id':m.MARKET_ID,'source':m.SOURCE,'valid_from':'2026-12-28','valid_until':'2027-01-02','offers':offers}))
            self.assertEqual(len(m.read_verified_snapshot(date(2027,1,1),f)[0]),25)
            with self.assertRaises(ValueError):m.read_verified_snapshot(date(2027,1,3),f)

    def test_archive_preserved_and_repeat_idempotent(self):
        original={'id':'rewe-original','store':'REWE','active':True,'history':[{'date':'2026-12-20','price':1}]}
        data={'products':[original.copy()]}
        offer=m.parse_tile(tile(),'123','2026/53')
        today=date(2027,1,1);period=('2026-12-28','2027-01-02')
        m.apply_store(data,[offer],period,today)
        m.apply_store(data,[offer],period,today)
        self.assertEqual(data['products'][0],original)
        self.assertEqual(len(data['products'][1]['history']),1)
        self.assertEqual(data['products'][1]['history'][0]['normalized_price'],6.58)
        m.expire_invalid_store(data,date(2027,1,3))
        self.assertTrue(data['products'][0]['active'])
        self.assertFalse(data['products'][1]['active'])
        self.assertEqual(len(data['products'][1]['history']),1)

if __name__=='__main__':unittest.main()
