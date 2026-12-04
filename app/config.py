import os

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://khata:khata@localhost:5432/khata")
POOL_MAX = int(os.environ.get("POOL_MAX", "10"))           # database connections per server process
MAX_AMOUNT = int(os.environ.get("MAX_AMOUNT", "10000000"))  # per transaction, in paise (default Rs 1,00,000)
LOCK_TIMEOUT = os.environ.get("LOCK_TIMEOUT", "3s")         # give up waiting for a row lock after this
EXTERNAL_ACCOUNT = 1
