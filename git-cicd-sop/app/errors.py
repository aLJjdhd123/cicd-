class AdapterError(RuntimeError):
    """外部服务适配器调用失败。"""


class PipelineError(RuntimeError):
    """流水线状态不允许当前操作。"""
