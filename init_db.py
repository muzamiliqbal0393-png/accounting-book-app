"""Initialize local SQLite or the shared PostgreSQL identity registry."""
from app import init_db, init_platform_db, DB_PATH, USE_POSTGRES
if USE_POSTGRES:
    init_platform_db()
    print('MizanBooks identity registry ready. Each business gets a private schema on signup.')
else:
    init_db()
    print(f'Local SQLite book ready: {DB_PATH}')
