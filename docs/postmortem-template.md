# Postmortem template

Copy this template for every incident that affected users or data. The review is blameless: describe decisions and the information available at the time, not who was at fault.

This repository is public. Keep completed postmortems with production details in the private configuration repository. Never include prompts, documents, client data, secrets or production addresses.

## Summary

| Field | Value |
| --- | --- |
| Title | |
| Date | |
| Author | |
| Status | draft, reviewed or closed |
| Severity | |
| Duration | from start to recovery |

One paragraph: what failed, who noticed and how it was resolved.

## Impact

- Affected services and departments:
- Failed or delayed requests (with the source of the number):
- Data lost or exposed:

## Timeline

Times in Europe/Kyiv.

| Time | Event |
| --- | --- |
| | Change or trigger |
| | First symptom |
| | Alert or report |
| | Diagnosis |
| | Mitigation |
| | Recovery confirmed |

## Detection

Which alert fired, after how long, and whether its runbook helped. If a person noticed first, say why no alert did.

## Cause

The trigger and the conditions that let it have this effect. Separate what was verified from what is assumed, with links to logs or dashboards that contain no sensitive data.

## Recovery

What restored the service: rollback, restore from backup or a manual change. A manual change must be moved into Git within 24 hours; link the pull request.

## Lessons

- What worked:
- What did not:
- Where we were lucky:

## Actions

| Action | Type (prevent, detect, recover) | Owner | Due date | Issue |
| --- | --- | --- | --- | --- |
| | | | | |
