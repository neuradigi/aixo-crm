"""Import every ORM model module so ``Base.metadata`` is complete.

SQLAlchemy only knows a table once its model module has been imported.
Alembic autogenerate (``alembic/env.py``) and the test fixtures that
build the schema with ``Base.metadata.create_all`` (``tests/conftest.py``)
both import this module, so the two always see every table.

Every module under ``src/app`` that declares ``__tablename__`` is listed;
``tests/test_model_imports_complete.py`` fails when a new one is missing.
This module sits above core/ and packs/ (like main.py) — core never
imports packs.
"""

from src.app.core.activities import models as _activities  # noqa: F401
from src.app.core.ai_assistants import models as _ai_assistants  # noqa: F401
from src.app.core.appointments import models as _appointments  # noqa: F401
from src.app.core.audit import models as _audit  # noqa: F401
from src.app.core.auth import models as _auth  # noqa: F401
from src.app.core.automation import models as _automation  # noqa: F401
from src.app.core.billing import models as _billing  # noqa: F401
from src.app.core.calls import models as _calls  # noqa: F401
from src.app.core.campaigns import models as _campaigns  # noqa: F401
from src.app.core.catalog import models as _catalog  # noqa: F401
from src.app.core.channel_endpoints import models as _channel_endpoints  # noqa: F401
from src.app.core.chatbots import models as _chatbots  # noqa: F401
from src.app.core.contacts import models as _contacts  # noqa: F401
from src.app.core.contacts.groups import models as _contact_groups  # noqa: F401
from src.app.core.contacts.imports import models as _contact_imports  # noqa: F401
from src.app.core.conversations import models as _conversations  # noqa: F401
from src.app.core.custom_events import models as _custom_events  # noqa: F401
from src.app.core.custom_fields import models as _custom_fields  # noqa: F401
from src.app.core.dev import models as _dev  # noqa: F401
from src.app.core.email import models as _email  # noqa: F401
from src.app.core.email.mailgun import audit_deliveries as _mailgun_deliveries  # noqa: F401
from src.app.core.email.mailgun import dlq_models as _mailgun_dlq  # noqa: F401
from src.app.core.email.quarantine import models as _email_quarantine  # noqa: F401
from src.app.core.email.reputation import models as _email_reputation  # noqa: F401
from src.app.core.email.tracking import models as _email_tracking  # noqa: F401
from src.app.core.email_sender_setup import models as _email_sender_setup  # noqa: F401
from src.app.core.email_senders import models as _email_senders  # noqa: F401
from src.app.core.email_sequences import models as _email_sequences  # noqa: F401
from src.app.core.embed import models as _embed  # noqa: F401
from src.app.core.integrations import models as _integrations  # noqa: F401
from src.app.core.integrations.ai import models as _integrations_ai  # noqa: F401
from src.app.core.integrations.google_calendar import models as _google_calendar  # noqa: F401
from src.app.core.integrations.meta import models as _integrations_meta  # noqa: F401
from src.app.core.integrations.whatsapp import models as _whatsapp  # noqa: F401
from src.app.core.invitations import models as _invitations  # noqa: F401
from src.app.core.leads import models as _leads  # noqa: F401
from src.app.core.leads.auto_send import models as _auto_send  # noqa: F401
from src.app.core.leads.imports import models as _lead_imports  # noqa: F401
from src.app.core.notifications import models as _notifications  # noqa: F401
from src.app.core.packs import models as _packs  # noqa: F401
from src.app.core.permissions import models as _permissions  # noqa: F401
from src.app.core.pipelines import models as _pipelines  # noqa: F401
from src.app.core.reviews import models as _reviews  # noqa: F401
from src.app.core.saved_views import models as _saved_views  # noqa: F401
from src.app.core.settings import models as _settings  # noqa: F401
from src.app.core.staff import models as _staff  # noqa: F401
from src.app.core.staff_portal import models as _staff_portal  # noqa: F401
from src.app.core.standard_fields import models as _standard_fields  # noqa: F401
from src.app.core.subscriptions import models as _subscriptions  # noqa: F401
from src.app.core.tasks import models as _tasks  # noqa: F401
from src.app.core.templates import models as _templates  # noqa: F401
from src.app.core.templates import sms_extension as _templates_sms  # noqa: F401
from src.app.core.tenants import models as _tenants  # noqa: F401
from src.app.core.users import models as _users  # noqa: F401
from src.app.core.walk_ins import models as _walk_ins  # noqa: F401
from src.app.core.workflows import models as _workflows  # noqa: F401
from src.app.packs.furniture.modules.custom_orders import models as _fp_custom_orders  # noqa: F401
from src.app.packs.furniture.modules.field_ops import models as _fp_field_ops  # noqa: F401
from src.app.packs.furniture.modules.inventory import models as _fp_inventory  # noqa: F401
from src.app.packs.real_estate.modules.property import models as _rp_property  # noqa: F401
