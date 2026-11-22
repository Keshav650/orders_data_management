import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from manage_data import plan,migrate,inspect_database,full_backup,contained
from data_paths import database,check_default,PROJECT

class StorageTests(unittest.TestCase):
    def create(self,path,text):
        path.parent.mkdir(parents=True,exist_ok=True)
        with closing(sqlite3.connect(path)) as db:
            db.execute('CREATE TABLE records(id INTEGER PRIMARY KEY,value TEXT,payload BLOB)')
            db.execute('INSERT INTO records VALUES (1,?,?)',(text,b'original bytes\x00'));db.commit()
    def test_migration_preserves_data_and_archives_originals(self):
        with tempfile.TemporaryDirectory() as temp:
            base=Path(temp);project=base/'project';central=base/'central';cloud=project/'data/backups';old=base/'old-inventory'
            for p in ('amazon','flipkart','meesho'):self.create(project/p/'data'/(p+'.sqlite3'),p)
            self.create(old/'inventory.sqlite3','stock')
            self.create(project/'flipkart/data/history.sqlite3','archive')
            self.create(project/'inventory/data/backups/old.sqlite3','backup')
            source=inspect_database(project/'meesho/data/meesho.sqlite3')
            spec=plan(project,central,cloud,old,stamp='test');result=migrate(spec)
            self.assertEqual(len(result['files']),4)
            self.assertEqual(inspect_database(central/'meesho/meesho.sqlite3'),source)
            self.assertFalse((project/'meesho/data/meesho.sqlite3').exists())
            self.assertTrue((central/'archive/project/flipkart/data/history.sqlite3').exists())
            self.assertTrue((central/'archive/migrated-originals/test/project/meesho/data/meesho.sqlite3').exists())
            self.assertTrue((cloud/'legacy/test/inventory/data/backups/old.sqlite3').exists())
            backup=full_backup(central,cloud);self.assertEqual(backup['databases'],4)
            self.assertEqual(inspect_database(Path(backup['directory'])/'meesho/meesho.sqlite3'),source)
            with self.assertRaises(ValueError):plan(project,central,cloud,old)
    def test_refuses_overwrite_and_unsafe_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);project=root/'project';self.create(project/'amazon/data/amazon.sqlite3','keep')
            central=root/'central';self.create(central/'amazon/amazon.sqlite3','different')
            with self.assertRaises(ValueError):plan(project,central,project/'data/backups',root/'old')
            with self.assertRaises(ValueError):contained(root/'escape',central)
            with self.assertRaises(ValueError):plan(project,project/'synced',project/'data/backups',root/'old')
    def test_missing_central_database_never_silently_recreates(self):
        with tempfile.TemporaryDirectory() as temp,patch.dict(os.environ,{'ORDER_RECON_DATA_DIR':temp}):
            Path(temp,'storage.json').write_text('{}')
            with self.assertRaises(ValueError):check_default(database('amazon'),'amazon')
            with self.assertRaises(ValueError):check_default(PROJECT/'amazon/data/amazon.sqlite3','amazon')
            check_default(Path(temp)/'explicit-test.sqlite3','amazon')

if __name__=='__main__':unittest.main()
