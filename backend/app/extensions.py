from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()
migrate = Migrate()
# Storage URI and limits come from app.config (RATELIMIT_*), set in create_app.
limiter = Limiter(key_func=get_remote_address)
