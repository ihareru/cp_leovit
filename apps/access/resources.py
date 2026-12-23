"""Fixed demo resources; replace with per-user assignments in the next stage."""

DEMO_RESOURCES = (
    ("common", r"\\air\common"),
    ("exchange", r"\\air\exchange"),
    ("latvia", r"\\air\Экспорт\Латвия"),
)


def get_demo_resources():
    return [
        {
            "name": unc_path.rstrip("\\").rsplit("\\", 1)[-1],
            "url": f"leovit-resource://open/{resource_id}",
        }
        for resource_id, unc_path in DEMO_RESOURCES
    ]
