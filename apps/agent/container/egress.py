#!/usr/bin/env python3
"""Prints the Envoy configuration that lets the agent reach only the listed host:port addresses."""

import json
import os
import re
import sys

ADDRESS = re.compile(r"(?P<host>[a-z0-9]([a-z0-9.-]*[a-z0-9])?):(?P<port>[1-9][0-9]{0,4})")
CACHE = {"name": "egress", "dns_lookup_family": "V4_PREFERRED"}
TYPE = "type.googleapis.com/envoy.extensions."


def config(addresses):
    for address in addresses:
        match = ADDRESS.fullmatch(address)
        if not match or int(match["port"]) > 65535:
            raise ValueError(f"not a host:port address: {address!r}")
    if not addresses:
        raise ValueError("no allowed address: set AGENT_ALLOWED_HOSTS or pass host:port arguments")
    # A plain HTTP request to port 80 names no port.
    domains = list(addresses) + [a.removesuffix(":80") for a in addresses if a.endswith(":80")]
    forward = {"cluster": "forward", "timeout": "0s"}
    refused = {"status": 403, "body": {"inline_string": "egress denied\n"}}
    hosts = [
        {"name": "allowed", "domains": domains, "routes": [
            {"match": {"connect_matcher": {}}, "route": {**forward, "upgrade_configs": [{"upgrade_type": "CONNECT", "connect_config": {}}]}},
            {"match": {"prefix": "/"}, "route": forward},
        ]},
        {"name": "denied", "domains": ["*"], "routes": [
            {"match": {"connect_matcher": {}}, "direct_response": refused},
            {"match": {"prefix": "/"}, "direct_response": refused},
        ]},
    ]
    manager = {
        "@type": TYPE + "filters.network.http_connection_manager.v3.HttpConnectionManager",
        "stat_prefix": "egress",
        "upgrade_configs": [{"upgrade_type": "CONNECT"}],
        "stream_idle_timeout": "3600s",
        # Only the address and the status: paths and queries may carry data.
        "access_log": [{"name": "envoy.access_loggers.stdout", "typed_config": {
            "@type": TYPE + "access_loggers.stream.v3.StdoutAccessLog",
            "log_format": {"text_format_source": {"inline_string": "%START_TIME% %REQ(:METHOD)% %REQ(:AUTHORITY)% %RESPONSE_CODE%\n"}},
        }}],
        "http_filters": [
            {"name": "envoy.filters.http.dynamic_forward_proxy", "typed_config": {"@type": TYPE + "filters.http.dynamic_forward_proxy.v3.FilterConfig", "dns_cache_config": CACHE}},
            {"name": "envoy.filters.http.router", "typed_config": {"@type": TYPE + "filters.http.router.v3.Router"}},
        ],
        "route_config": {"virtual_hosts": hosts},
    }
    return {"static_resources": {
        "listeners": [{"name": "egress", "address": {"socket_address": {"address": "0.0.0.0", "port_value": 3128}},
                       "filter_chains": [{"filters": [{"name": "envoy.filters.network.http_connection_manager", "typed_config": manager}]}]}],
        "clusters": [{"name": "forward", "lb_policy": "CLUSTER_PROVIDED", "cluster_type": {
            "name": "envoy.clusters.dynamic_forward_proxy",
            "typed_config": {"@type": TYPE + "clusters.dynamic_forward_proxy.v3.ClusterConfig", "dns_cache_config": CACHE}}}],
    }}


if __name__ == "__main__":
    try:
        print(json.dumps(config(sys.argv[1:] or os.environ.get("AGENT_ALLOWED_HOSTS", "").split()), indent=2))
    except ValueError as error:
        sys.exit(f"egress: {error}")
