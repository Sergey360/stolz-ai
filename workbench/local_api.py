"""Use the shared gateway with the complete Stolz AI policy and profile."""

from functools import partial

from gigacode2api import local_api as gateway

from .profile import policy

MAX_BODY = gateway.MAX_BODY
local_server = partial(gateway.local_server, load_policy=policy)
serve = partial(gateway.serve, load_policy=policy, title="Stolz AI API")
show_models = partial(gateway.show_models, command="gigasdlc api")
