"""Safe public failures for execution supervision."""


class StreamStateUnavailable(RuntimeError):
    code = "stream_state_unavailable"


class LeaseHeartbeatUnavailable(RuntimeError):
    code = "lease_heartbeat_unavailable"


class ExecutionAuthorizationRevoked(RuntimeError):
    code = "authorization_revoked"


class CallHistoryUnknown(RuntimeError):
    code = "legacy_call_usage_unknown"

    def __init__(self):
        super().__init__("历史调用用量不可确认，已保存阶段成果，请重新发起")


class CallStorageUnavailable(RuntimeError):
    code = "call_storage_unavailable"

    def __init__(self):
        super().__init__("无法保存或核验调用额度，已停止新增调用")


class StructuredRepairOutcomeUnknown(RuntimeError):
    code = "structured_repair_outcome_unknown"

    def __init__(self):
        super().__init__("结构化纠错已预占但没有已提交结果，已停止重复发送")


class CallLimitExceeded(RuntimeError):
    def __init__(self, code):
        messages = {
            "decision_budget_exceeded": "达到本次运行的决策调用上限",
            "tool_budget_exceeded": "达到本次运行的工具尝试上限",
            "compose_budget_exceeded": "本次执行尝试已预占回答生成",
        }
        self.code = code
        super().__init__(messages[code])


class RunBudgetExceeded(RuntimeError):
    def __init__(self, code):
        messages = {
            "active_budget_exceeded": "达到本次运行的累计活动时间上限，已保存阶段成果",
            "wall_budget_exceeded": "达到本次运行的总墙钟时间上限，已保存阶段成果",
            "decision_budget_exceeded": "达到本次运行的决策调用上限，已保存阶段成果",
            "tool_budget_exceeded": "达到本次运行的工具尝试上限，已保存阶段成果",
            "compose_budget_exceeded": "本次执行尝试已预占回答生成，已保存阶段成果",
        }
        self.code = code
        super().__init__(messages[code])
