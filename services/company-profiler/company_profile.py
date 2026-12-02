"""Validate versioned issuer and instrument profiles."""

import json
from datetime import datetime
from urllib.parse import urlsplit


def _timestamp(value):
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("company profiles require timezone-aware dates")
    return parsed


def read_catalog(path):
    with path.open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    if not 0 < len(raw) <= 1024 * 1024:
        raise ValueError("invalid company profile catalog size")
    document = json.loads(raw)
    if document.get("schema_version") != 1 or not isinstance(document.get("profiles"), list):
        raise ValueError("invalid company profile catalog")
    return document["profiles"]


def select_profiles(profiles, positions, as_of):
    cutoff = _timestamp(as_of)
    instruments = {p["instrument_uid"]: (p["ticker"], p["instrument_type"]) for p in positions
                   if p["instrument_type"] in {"share", "bond"}}
    selected, versions = {}, set()
    for profile in profiles:
        uid = profile["instrument_uid"]
        if instruments.get(uid) != (profile["ticker"], profile.get("instrument_type", "share")):
            continue
        known = _timestamp(profile["available_at"])
        version = profile["version"]
        if type(version) is not int or version < 1 or (uid, version) in versions:
            raise ValueError("invalid or duplicate company profile version")
        versions.add((uid, version))
        if known > cutoff:
            continue
        validate_profile(profile)
        marker = known, version
        if uid not in selected or marker > selected[uid][0]:
            selected[uid] = (marker, profile)
    return {uid: profile for uid, (_, profile) in selected.items()}


def validate_profile(profile):
    uid, ticker, version = (profile[k] for k in ("instrument_uid", "ticker", "version"))
    if not all(isinstance(s, str) and 0 < len(s) <= 128 for s in (uid, ticker)):
        raise ValueError("invalid company instrument identity")
    if type(version) is not int or not 1 <= version <= 2_147_483_647:
        raise ValueError("invalid company profile version")
    _timestamp(profile["available_at"])
    source = urlsplit(profile["source_url"])
    if source.scheme != "https" or not source.hostname or source.username or source.password:
        raise ValueError("expected a public HTTPS source")
    factors = profile["factors"]
    metadata = profile.get("market_metadata")
    instrument_type = profile.get("instrument_type", "share")
    if instrument_type not in {"share", "bond"} or (metadata is not None and (
            not isinstance(metadata, dict) or not 1 <= len(metadata) <= 10
            or any(not isinstance(value, str) or not 0 < len(value) <= 256 for value in metadata.values())
            or not {"name", "isin", "security_type"} <= metadata.keys())):
        raise ValueError("invalid instrument metadata")
    if metadata and "moex_emitter_id" in metadata:
        issuer_id = metadata["moex_emitter_id"]
        if (source.hostname != "iss.moex.com" or source.path != f"/iss/securities/{ticker}.json"
                or not issuer_id.isascii() or not issuer_id.isdecimal() or issuer_id.startswith("0")
                or len(issuer_id) > 12):
            raise ValueError("invalid MOEX issuer identity")
    if not isinstance(factors, dict) or len(factors) > 12 or (not factors and metadata is None) or not all(
            isinstance(query, str) and 0 < len(query.strip()) <= 280 for query in factors.values()):
        raise ValueError("expected source-backed factor context")
    if "instrument_name" in profile:
        _timestamp(profile["metadata_captured_at"])
        if not isinstance(profile["instrument_name"], str) or not 0 < len(profile["instrument_name"]) <= 256:
            raise ValueError("invalid broker instrument name")


def read_profiles(path, positions, as_of):
    return select_profiles(read_catalog(path), positions, as_of)
