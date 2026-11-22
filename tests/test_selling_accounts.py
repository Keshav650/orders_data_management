import sqlite3,subprocess,sys,tempfile,unittest
from contextlib import closing
from pathlib import Path
ROOT=Path(__file__).resolve().parent.parent;sys.path.insert(0,str(ROOT))
from selling_accounts import Accounts,read_accounts

class RegistryTests(unittest.TestCase):
    def test_account_paths_names_and_default_data(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'original.sqlite3'
            with closing(sqlite3.connect(path)) as db:db.execute('CREATE TABLE keep(value)');db.execute("INSERT INTO keep VALUES ('original')");db.commit()
            original=path.read_bytes();accounts=Accounts(path,'flipkart')
            def initialize(p):
                with closing(sqlite3.connect(p)) as db:db.execute('CREATE TABLE keep(value)')
            new=accounts.create('Second',initialize);self.assertEqual(accounts.resolve()[1],path.resolve());self.assertNotEqual(accounts.resolve(new['id'])[1],path)
            self.assertEqual(path.read_bytes(),original)
            with self.assertRaises(ValueError):accounts.create('SECOND',initialize)
            with self.assertRaises(ValueError):accounts.resolve('../../original.sqlite3')
            accounts.rename(new['id'],'New name');self.assertEqual(accounts.resolve(new['id'])[0],new['id'])
            with self.assertRaises(ValueError):accounts.request({'X-Selling-Account':new['id']},{'account':'flipkart-main'})
    def test_all_platform_servers(self):
        for platform in ('amazon','meesho','flipkart'):
            with self.subTest(platform=platform):
                result=subprocess.run([sys.executable,str(ROOT/'tests/check_account_server.py'),platform],cwd=ROOT/platform,capture_output=True,text=True,timeout=90)
                self.assertEqual(result.returncode,0,result.stdout+'\n'+result.stderr)

if __name__=='__main__':unittest.main()
