"""The old, private name of :mod:`argus_cortex.moderation.transport`. Import that instead.

Kept only because argus-curator's released versions import these names from here; it goes once curator's `dev` doesn't.
"""

from __future__ import annotations

from argus_cortex.moderation.transport import (  # noqa: F401
    _OPENER,
    CheckFailed,
    ModerationConfigError,
    _split_credentials,
    get_json,
    is_number,
    multipart_image,
    post_json,
    service_url,
    sibling_url,
)
from argus_cortex.moderation.transport import request_json as _request_json  # noqa: F401
