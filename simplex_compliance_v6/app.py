import os

from simplex_compliance.api import create_app

app = create_app(db_path=os.getenv('SIMPLEX_DB_PATH', 'simplex_compliance.db'))
