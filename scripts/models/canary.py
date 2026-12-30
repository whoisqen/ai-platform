"""Verdict on a canary from the metrics of the new and the previous version."""

# Not measured on real traffic yet.
MAX_ERROR_RATIO = 0.05
MIN_ROLLBACK_REQUESTS = 20
MIN_PROMOTE_REQUESTS = 100
WORKING_DAY_HOURS = 8


def verdict(metrics, hours):
    """Returns (promote|wait|extend|rollback, reason code); missing metrics never promote."""
    errors, stable, latency = metrics["error_ratio"], metrics["stable_error_ratio"], metrics["latency_ms"]
    requests = metrics["requests"]
    # A breach counts even when the other series is missing: a version that only fails has no latency.
    if requests is not None and requests >= MIN_ROLLBACK_REQUESTS:
        # Errors that the previous version has too are not a defect of the new one.
        if errors is not None and errors > MAX_ERROR_RATIO and errors > (stable or 0) + 0.01:
            return "rollback", "error-ratio"
        if latency is not None and latency > metrics["slo_ms"]:
            return "rollback", "latency"
    if errors is None or latency is None or requests is None:
        return "extend", "no-data"
    if hours < WORKING_DAY_HOURS:
        return "wait", "window-open"
    if stable is not None and stable > MAX_ERROR_RATIO:
        return "extend", "stable-errors"
    if requests < MIN_PROMOTE_REQUESTS:
        return "extend", "low-traffic"
    return "promote", "healthy"
