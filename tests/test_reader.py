import hashlib
import sqlite3
import unittest
from dataclasses import FrozenInstanceError, replace
from unittest.mock import patch

from kitsas2kirja.kitsas_reader import iter_vouchers
from reader_checks import verify


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE Tosite(id INTEGER PRIMARY KEY,pvm,tyyppi,tila,tunniste,
              sarja,otsikko,kumppani,laskupvm,erapvm,viite,json);
            CREATE TABLE Vienti(id INTEGER PRIMARY KEY,rivi,tosite,tyyppi,pvm,tili,
              kohdennus,selite,debetsnt,kreditsnt,eraid,alvprosentti,alvkoodi,
              kumppani,jaksoalkaa,jaksoloppuu,arkistotunnus,json);
            CREATE TABLE Liite(id INTEGER PRIMARY KEY,tosite,nimi,roolinimi,
              tyyppi,sha,data,luotu,json);
            INSERT INTO Tosite VALUES
              (1,'2024-01-03',100,100,8,'OS','Ääkköset',17,'2024-01-01',
               '2024-01-10','0012',x'7b7d'),
              (2,NULL,300,0,8,NULL,NULL,NULL,NULL,NULL,NULL,'{}');
            INSERT INTO Vienti VALUES
              (9,2,1,1,'2024-01-03',1910,0,'',NULL,101,9,NULL,0,NULL,NULL,NULL,NULL,NULL),
              (15,1,1,2,'2024-01-03',4000,4,'kulu',101,0,8,25.5,21,17,
               '2024-01-01','2024-01-31','007',x'7b7d'),
              (16,1,2,0,NULL,2001,0,NULL,0,NULL,NULL,NULL,0,NULL,NULL,NULL,NULL,NULL);
        """)
        self.data = b"%PDF-1.7\x00\xff\n"
        digest = hashlib.sha256(self.data).hexdigest()
        for i, parent, sha in [(1, 1, digest.encode()), (2, 1, digest), (3, 2, digest)]:
            self.db.execute("INSERT INTO Liite VALUES (?,?, 'ä.pdf','lasku',"
                            "'application/pdf',?,?,'2024-01-03','{}')",
                            (i, parent, sha, self.data))

    def test_exact_fields_and_links(self):
        v, deleted = iter_vouchers(self.db)
        self.assertEqual((v.id, v.number, v.kind, v.description, v.partner_id, v.reference),
                         (1, 8, 100, 'Ääkköset', 17, '0012'))
        self.assertEqual((v.date, v.invoice_date, v.due_date),
                         ('2024-01-03', '2024-01-01', '2024-01-10'))
        self.assertEqual((v.metadata, deleted.metadata), (b'{}', '{}'))
        x, y = v.postings
        self.assertEqual((x.id, y.id, x.account, x.vat_rate, x.vat_code), (15, 9, 4000, 25.5, 21))
        self.assertEqual((x.debit_cents, x.credit_cents, y.debit_cents, y.credit_cents),
                         (101, 0, None, 101))
        self.assertEqual((x.balance_item_id, x.allocation_id, x.archive_id), (8, 4, '007'))
        self.assertEqual((deleted.status, deleted.postings[0].id), (0, 16))
        self.assertEqual([f.id for f in v.attachments], [1, 2])
        self.assertEqual(deleted.attachments[0].content, self.data)
        self.assertEqual(v.attachments[0].filename, 'ä.pdf')
        self.assertEqual(verify(self.db), dict(tositteet=2, viennit=3, poistetut_tositteet=1,
                         poistettujen_viennit=1, liitteet=3, liitetavut=3*len(self.data)))
        with self.assertRaises(FrozenInstanceError):
            x.account = 1

    def test_corrupt_content(self):
        self.db.execute("UPDATE Liite SET data=x'ff' WHERE id=3")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            verify(self.db)

    def test_orphan(self):
        self.db.execute("UPDATE Vienti SET tosite=NULL WHERE id=9")
        with self.assertRaisesRegex(ValueError, "tositelinkki"):
            verify(self.db)

    def test_unmapped_column(self):
        self.db.execute("ALTER TABLE Tosite ADD COLUMN extra")
        with self.assertRaisesRegex(ValueError, "rakenne"):
            verify(self.db)

    def test_detect_changed_field(self):
        v, deleted = iter_vouchers(self.db)
        with patch("kitsas2kirja.kitsas_reader.iter_vouchers",
                   return_value=[replace(v, reference="12"), deleted]):
            with self.assertRaisesRegex(ValueError, "Tosite.viite"):
                verify(self.db)
