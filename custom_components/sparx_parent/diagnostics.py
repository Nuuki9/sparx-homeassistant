"""Download troubleshooting information without private homework or credentials."""

from .snapshot import export_snapshot


async def async_get_config_entry_diagnostics(hass, entry):
    coordinator = entry.runtime_data
    data = export_snapshot(coordinator)
    return {
        "schema_version": data["schema_version"],
        "data_status": data["data_status"],
        "last_full_success": data["observed_at"],
        "next_scheduled_sync": coordinator.next_sync.isoformat(),
        **coordinator.attempt,
        "email_status": coordinator.email.status,
        "health_reasons": list(coordinator.health.report().reasons),
        "subjects": [
            {
                "subject_id": subject["subject_id"],
                "data_status": subject["data_status"],
                "coverage": subject["coverage"],
                "assignment_count": len(subject["assignments"]),
                "missing_recognition": [
                    key for key, value in subject["recognition"].items() if value is None
                ],
            }
            for subject in data["subjects"]
        ],
    }
