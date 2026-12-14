"""Sales-flow definition operations."""

from ._tools import tool

TOOLS = [
    tool("create", "flow_create", "Create flow", ("name",)),
    tool("get", "flow_get", "Get flow", ("flow_id",), True),
    tool("list", "flow_list", "List flows", read_only=True),
    tool("step_add", "flow_step_add", "Add step", ("flow_id", "kind")),
    tool("step_update", "flow_step_update", "Update step", ("flow_id", "step_id")),
    tool("step_move", "flow_step_move", "Move step", ("flow_id", "step_id", "index")),
    tool("step_remove", "flow_step_remove", "Remove step", ("flow_id", "step_id")),
    tool("validate", "flow_validate", "Validate flow", ("flow_id",), True),
    tool("activate", "flow_activate", "Activate flow", ("flow_id",)),
    tool("deactivate", "flow_deactivate", "Deactivate flow", ("flow_id",)),
    tool("preview", "flow_preview", "无需录制或发送即可预览流程", ("sample_message",), True),
    tool("describe", "flow_describe", "应用程序显示的流程图", ("flow_id",), True),
]
