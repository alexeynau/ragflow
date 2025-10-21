# Gunicorn configuration file for RAGFlow production deployment
import multiprocessing
import os
from api import settings
from rag.utils.infinity_conn import InfinityConnection
from graphrag import search as kg_search
from rag.nlp import search

# Server socket
bind = f"{os.environ.get('RAGFLOW_HOST_IP', '0.0.0.0')}:{os.environ.get('RAGFLOW_HOST_PORT', '9380')}"
backlog = 2048

# Worker processes
workers = int(os.environ.get('GUNICORN_WORKERS', multiprocessing.cpu_count() * 2))
# IMPORTANT: Using 'gthread' instead of 'gevent' to avoid compatibility issues with:
# - pymysql (gevent monkey patching causes "reentrant call" errors)
# - asyncio MCP server (gevent breaks asyncio event loop)
# gthread provides true multi-threading within each worker process
worker_class = os.environ.get('GUNICORN_WORKER_CLASS', 'gthread')

# Threading settings (for gthread workers)
# Each worker will have multiple threads to handle concurrent requests
# Total concurrent requests = workers × threads
threads = int(os.environ.get('GUNICORN_THREADS', 4))

# Worker connections (for gevent workers, if explicitly enabled)
worker_connections = 1000
timeout = 300
keepalive = 10
max_requests = 2000
max_requests_jitter = 200

# CRITICAL: preload_app must be True to initialize database in master process
# This prevents database deadlocks when multiple workers try to run
# init_database_tables() and init_web_data() simultaneously
preload_app = True

# Logging
accesslog = '-'
errorlog = '-'
loglevel = 'info'
access_log_format = '%(h)s %(l)s %(u)s %(t)s "%(r)s" %(s)s %(b)s "%(f)s" "%(a)s" %(D)s'

# Process naming
proc_name = 'ragflow_gunicorn'

# Server mechanics
daemon = False
pidfile = '/tmp/ragflow_gunicorn.pid'
tmp_upload_dir = None

# Security
limit_request_line = 8192
limit_request_fields = 200
limit_request_field_size = 8190

# Performance tuning for RAGFlow
worker_tmp_dir = '/dev/shm'  # Use memory for temporary files if available

# SSL (if needed)
# keyfile = None
# certfile = None

# Environment variables that gunicorn should pass to workers
raw_env = [
    'PYTHONPATH=/ragflow/',
]

def on_starting(server):
    """
    Called just before the master process is initialized.
    This runs ONCE in the master process before any workers are forked.
    Initialize database here to prevent deadlocks from concurrent initialization.
    """
    server.log.info("=" * 80)
    server.log.info("RAGFlow Gunicorn master process starting...")
    server.log.info("Initializing database tables and data...")
    server.log.info("=" * 80)
    
    try:
        from api.db.db_models import init_database_tables
        from api.db.init_data import init_web_data
        
        init_database_tables()
        init_web_data()
        
        server.log.info("✓ Database initialization completed successfully")
    except Exception as e:
        server.log.error(f"✗ Database initialization failed: {e}")
        import traceback
        traceback.print_exc()
        raise

def when_ready(server):
    """Called just after the server is started."""
    server.log.info("RAGFlow Gunicorn server is ready. Production mode active.")

def worker_int(worker):
    """Called just after a worker exited on SIGINT or SIGQUIT."""
    worker.log.info("RAGFlow worker received INT or QUIT signal")

def pre_fork(server, worker):
    """Called just before a worker is forked."""
    server.log.info("RAGFlow worker about to be forked")

def post_fork(server, worker):
    """
    Called just after a worker has been forked.
    Recreate database connection pools to avoid sharing connections between processes.
    """
    server.log.info("RAGFlow worker spawned (pid: %s, age: %s)", worker.pid, worker.age)
    
    # Recreate database connection pool for this worker
    try:
        from api.db.db_models import DB
        if hasattr(DB, '_state'):
            DB._state.reset()
        server.log.info("Worker %s: Database connection pool recreated", worker.pid)
    except Exception as e:
        server.log.warning("Worker %s: Could not reset DB state: %s", worker.pid, e)
    
    # Initialize document store connections if using Infinity
    if os.environ.get("DOC_ENGINE") == "infinity":
        settings.docStoreConn = InfinityConnection()
        settings.retrievaler = search.Dealer(settings.docStoreConn)
        settings.kg_retrievaler = kg_search.KGSearch(settings.docStoreConn)
    
    # Start background progress update task ONLY in the first worker
    # This prevents multiple workers from running the same background task
    if worker.age == 0:
        server.log.info("Worker %s: Starting background progress update task", worker.pid)
        import threading
        from api.db.services.document_service import DocumentService
        from rag.utils.redis_conn import RedisDistributedLock
        
        def update_progress():
            """Background task to update document processing progress"""
            import uuid
            import time
            
            lock_value = str(uuid.uuid4())
            redis_lock = RedisDistributedLock("update_progress", lock_value=lock_value, timeout=60)
            server.log.info("update_progress lock_value: %s", lock_value)
            
            while True:
                try:
                    if redis_lock.acquire():
                        DocumentService.update_progress()
                        redis_lock.release()
                    time.sleep(6)
                except Exception:
                    server.log.exception("update_progress exception")
                    try:
                        redis_lock.release()
                    except Exception:
                        pass
                    time.sleep(6)
        
        thread = threading.Thread(target=update_progress, daemon=True, name="DocumentProgressUpdater")
        thread.start()
        server.log.info("Worker %s: Background progress task started", worker.pid)
    else:
        server.log.info("Worker %s: Skipping background tasks (not primary worker)", worker.pid)

def worker_abort(worker):
    """Called when a worker received the SIGABRT signal."""
    worker.log.info("RAGFlow worker received SIGABRT signal")