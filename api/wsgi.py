#
#  Copyright 2024 The InfiniFlow Authors. All Rights Reserved.
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
#

#
#  Copyright 2024 The InfiniFlow Authors. All Rights Reserved.
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
#

"""
WSGI entry point for RAGFlow application.

This module provides the WSGI application interface for production deployment
with Gunicorn or other WSGI servers.

IMPORTANT NOTES:
1. Database initialization is handled by gunicorn.conf.py:on_starting() hook
   to prevent deadlocks when multiple workers start simultaneously.
2. Background tasks (update_progress) are started by gunicorn.conf.py:post_fork()
   in only the first worker to avoid duplication.
3. Do NOT use gevent worker class - it's incompatible with pymysql and asyncio.
   Use 'gthread' worker class instead for multi-threading support.
"""

import os
import sys
import logging

from api.utils.log_utils import init_root_logger
from plugin import GlobalPluginManager

# Initialize logging first
init_root_logger("ragflow_server")

import signal
import threading

from api import settings
from api.apps import app
from api.db.runtime_config import RuntimeConfig
from api.db.services.document_service import DocumentService
from api import utils

from api.db.db_models import init_database_tables as init_web_db
from api.db.init_data import init_web_data
from api.versions import get_ragflow_version
from rag.settings import print_rag_settings

# Global variables for standalone mode
stop_event = threading.Event()

RAGFLOW_DEBUGPY_LISTEN = int(os.environ.get('RAGFLOW_DEBUGPY_LISTEN', "0"))


def signal_handler(sig, frame):
    """Handle shutdown signals gracefully (standalone mode only)"""
    logging.info("Received shutdown signal, stopping background tasks...")
    stop_event.set()
    logging.info("Background tasks stopped")
    sys.exit(0)


def initialize_ragflow():
    """
    Initialize RAGFlow application.
    
    When running with Gunicorn (preload_app=True), database initialization
    is skipped here as it's handled by the on_starting() hook in gunicorn.conf.py
    to prevent deadlocks from concurrent initialization by multiple workers.
    """
    # Check if we're running in Gunicorn worker
    is_gunicorn_worker = 'gunicorn' in sys.modules
    
    if is_gunicorn_worker:
        logging.info("Running in Gunicorn worker - skipping DB initialization")
        logging.info("Database should be initialized via gunicorn.conf.py:on_starting hook")
        
        # Only basic initialization in worker
        settings.init_settings()
        RuntimeConfig.init_env()
        RuntimeConfig.init_config(JOB_SERVER_HOST=settings.HOST_IP, HTTP_PORT=settings.HOST_PORT)
        GlobalPluginManager.load_plugins()
        
        # Signal handlers only in workers
        signal.signal(signal.SIGINT, signal_handler)
        signal.signal(signal.SIGTERM, signal_handler)
        
        logging.info("RAGFlow worker initialized successfully")
        return
    
    # Full initialization for standalone mode (python api/wsgi.py)
    logging.info(r"""
        ____   ___    ______ ______ __               
       / __ \ /   |  / ____// ____// /____  _      __
      / /_/ // /| | / / __ / /_   / // __ \| | /| / /
     / _, _// ___ |/ /_/ // __/  / // /_/ /| |/ |/ / 
    /_/ |_|/_/  |_|\____//_/    /_/ \____/ |__/|__/                             

    """)
    logging.info(f'RAGFlow version: {get_ragflow_version()}')

    settings.init_settings()
    print_rag_settings()

    if RAGFLOW_DEBUGPY_LISTEN > 0:
        logging.info(f"debugpy listen on {RAGFLOW_DEBUGPY_LISTEN}")
        try:
            import debugpy
            debugpy.listen(("0.0.0.0", RAGFLOW_DEBUGPY_LISTEN))
        except ImportError:
            logging.warning("debugpy not installed, skipping debug listener")

    # Initialize database (only in standalone mode)
    logging.info("Initializing database...")
    init_web_db()
    init_web_data()

    # Initialize runtime config
    RuntimeConfig.init_env()
    RuntimeConfig.init_config(JOB_SERVER_HOST=settings.HOST_IP, HTTP_PORT=settings.HOST_PORT)

    # Load plugins
    GlobalPluginManager.load_plugins()

    # Set up signal handlers
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    logging.info("RAGFlow WSGI application initialized successfully")


# Initialize the application when module is imported
initialize_ragflow()

# Export the Flask app for WSGI
application = app

if __name__ == '__main__':
    # This should not be used in production
    logging.warning("=" * 80)
    logging.warning("⚠️  DEVELOPMENT MODE WARNING ⚠️")
    logging.warning("Running WSGI module directly is NOT recommended for production!")
    logging.warning("")
    logging.warning("For production deployment, use:")
    logging.warning("  gunicorn -c conf/gunicorn.conf.py api.wsgi:application")
    logging.warning("=" * 80)
    
    from werkzeug.serving import run_simple

    run_simple(
        hostname=settings.HOST_IP,
        port=settings.HOST_PORT,
        application=app,
        threaded=True,
        use_reloader=False,
        use_debugger=False,
    )