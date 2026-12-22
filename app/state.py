"""Objects set up at startup and shared by every module (read them as state.X, never import the names)."""

STORE = None           # db.Store
STORAGE = None         # storage.Storage
STATIC_VERSION = "0"   # cache-busting hash of static/
INDEX_HTML = b""
