"""Settings from environment variables. Nothing here is a secret except the CareLineLive
token, which is read at the moment of use and never stored in a variable that is logged."""

import os

RUN_TTL_MINUTES = float(os.environ.get("RUN_TTL_MINUTES", "60"))
MAX_UPLOAD_MB = float(os.environ.get("MAX_UPLOAD_MB", "25"))
# Which CareLineLive teams make up each planning region ({region: [teams]}). Overridden by
# agency.team_regions in the settings file. Leeds, Weymouth and Dorchester are three separate
# planning areas, each with its own carers.
DEFAULT_TEAM_REGIONS = {"Leeds": ["Leeds"], "Weymouth": ["Weymouth"], "Dorchester": ["Dorchester"]}
# Old names for a region (lower case): older settings files and routing settings say "Dorset".
REGION_ALIASES = {"dorset": "Weymouth"}
# Regions that share one OSRM road map (lower case). A URL given under any name of a group (or
# "Dorset", the alias) serves every region of the group unless that region has its own URL.
SHARED_ROAD_MAPS = [("weymouth", "dorchester")]


def fake_api() -> bool:
    """True when ENGINE_FAKE_API is 1/true/yes: serve made-up CareLineLive data, no network."""
    return os.environ.get("ENGINE_FAKE_API", "").strip().lower() in {"1", "true", "yes"}
