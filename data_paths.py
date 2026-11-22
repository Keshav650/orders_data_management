"""One authoritative working-data root; completed backups live separately."""
import os
from pathlib import Path

PROJECT=Path(__file__).resolve().parent
PLATFORMS=('amazon','flipkart','meesho','inventory')

def local_appdata():
    value=Path(os.environ.get('LOCALAPPDATA',str(Path.home()/'.local/share')))
    # Codex's sandbox can virtualize LOCALAPPDATA. Never put business data in
    # that temporary sandbox or let read tools mistake it for the live location.
    if os.name=='nt' and '#!sandbox.' in str(value):
        return Path(os.environ.get('USERPROFILE',str(Path.home())))/'AppData'/'Local'
    return value

def data_root():
    base=local_appdata()
    return Path(os.environ.get('ORDER_RECON_DATA_DIR',str(base/'OrderDataRecon'/'data'))).expanduser().resolve()

def database(platform):
    if platform not in PLATFORMS:raise ValueError('Unknown application')
    return data_root()/platform/(platform+'.sqlite3')

def backup_root():return (PROJECT/'data'/'backups').resolve()

def marketplace_folder(project,platform):
    # A different explicit project root is a test/portable fixture, not live data.
    return database(platform).parent if Path(project).resolve()==PROJECT else Path(project)/platform/'data'

def check_default(path,platform):
    path=Path(path).resolve()
    legacy=PROJECT/platform/'data'/(platform+'.sqlite3')
    committed=(data_root()/'storage.json').exists()
    if committed and path==legacy.resolve():raise ValueError('This database location was retired. Use the centralized database instead.')
    if path!=database(platform):return
    if committed and path.exists():return
    if committed or legacy.exists():
        raise ValueError('Central database is missing. Run manage_data.py migrate --apply or restore a verified backup; a blank database will not be created.')
