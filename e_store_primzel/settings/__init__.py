from split_settings.tools import include, optional
from .payment import *
from .mail import *
from .logging import *
from .base import *
from .install_apps import *
from .celery import *
from .templates import *
from .database import *
from .middleware import *
from .application_defination import *
from .multitenant import *
from .aws import *
from .sandbox import *
from .themes import *
# from .apm import *

include(
    optional('env/local.py'),
    scope=locals()
)
