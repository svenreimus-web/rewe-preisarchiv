import unittest
from unittest.mock import patch
from datetime import date
import edeka_current as e
import crawler_pages as c

class OfferTests(unittest.TestCase):
    def test_year_boundary(self):
        for text in ('28.12.2026–02.01.2027','28.12.–02.01.2027','Gültig vom 28.12.2026 bis zum 02.01.2027'):
            self.assertEqual(e.parse_period(text),('2026-12-28','2027-01-02'))
        self.assertIsNone(e.parse_period('28.12.2027–02.01.2027'))
        self.assertIsNone(e.parse_period('30.02.2027–02.03.2027'))
        self.assertEqual(c.parse_period('28.12.–02.01.2027'),{'valid_from':'2026-12-28','valid_until':'2027-01-02'})

    def test_html_cards(self):
        def card(i, prices):
            return f'<li id="filter-results-item-{i}"><article><h4><span class="sr-only">Angebot:</span> Probe {i}</h4>{prices}<p>250 g</p><img src="https://offer-images.api.edeka/test.png"></article></li>'
        normal='<span class="sr-only">Festpreis von 3.59€</span>'
        app='<span class="sr-only">App Preis von 3.29€</span>'
        raw=('<h2>Angebote der Woche bei EDEKA Buch</h2> Gültig vom 28.12.2026 bis zum 02.01.2027.'+
             ''.join(card(i,app+normal) for i in range(25))+card(99,app)).encode()
        with patch.object(e,'require_current'):
            items,period,cards=e.parse_market_html(raw,e.MARKETS['EDEKA_BUCH'])
        self.assertEqual((len(items),cards,period),(25,26,('2026-12-28','2027-01-02')))
        self.assertTrue(all(x['price']==3.59 for x in items))
        with patch.object(e,'require_current'):
            with self.assertRaises(RuntimeError):e.parse_market_html(raw,e.MARKETS['EDEKA_HALLER'])

    def test_failed_import_does_not_advertise_expired_prices(self):
        data={'validity':{'EDEKA_BUCH':{'valid_from':'2026-12-28','valid_until':'2027-01-02'}},
              'products':[{'id':'one','store':'EDEKA_BUCH','active':True,'history':[{'date':'2026-12-28','price':2}]}]}
        e.expire_invalid_store(data,'EDEKA_BUCH',date(2027,1,1))
        self.assertTrue(data['products'][0]['active'])
        e.expire_invalid_store(data,'EDEKA_BUCH',date(2027,1,3))
        self.assertFalse(data['products'][0]['active'])
        self.assertEqual(len(data['products'][0]['history']),1)
        self.assertEqual(data['last_import_count']['EDEKA_BUCH'],0)

    def test_archive_preserved(self):
        data={'products':[{'id':'rewe-original','store':'REWE','history':[{'date':'2026-12-20','price':1}]},
                          {'id':'edeka_buch-probe','store':'EDEKA_BUCH','history':[{'date':'2026-12-20','price':2}]}]}
        old=data['products'][0].copy()
        with patch.object(e,'require_current'):
            e.apply_store(data,'EDEKA_BUCH',e.MARKETS['EDEKA_BUCH'],[{'name':'Probe','price':3.59,'quantity':'250 g'}],('2026-12-28','2027-01-02'),'test')
        self.assertEqual(data['products'][0],old)
        self.assertEqual(len(data['products'][1]['history']),2)

if __name__=='__main__':
    unittest.main()
