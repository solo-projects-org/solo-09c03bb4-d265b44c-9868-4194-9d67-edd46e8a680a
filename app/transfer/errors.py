from __future__ import annotations


class TransferError(Exception):
    """接续归并领域错误基类，携带结构化 details。"""

    code = "transfer_error"
    http_status = 400

    def __init__(self, message: str, details: list[dict] | None = None):
        super().__init__(message)
        self.message = message
        self.details = details or []


class TransferRequestError(TransferError):
    """请求格式/数值语义错误。"""

    code = "invalid_request"
    http_status = 422


class TransferNotFoundError(TransferError):
    code = "batch_not_found"
    http_status = 404


class TransferConflictError(TransferError):
    """批编号重复等资源冲突。"""

    code = "transfer_conflict"
    http_status = 409


class TransferVersionError(TransferError):
    """换报所带版号与当前版不一致（过期提交）。"""

    code = "version_conflict"
    http_status = 409


class TransferRejectionError(TransferError):
    """接续关系整表校验未通过（未知段号/成环/分叉/合流/计划班被接续）。"""

    code = "connection_rejected"
    http_status = 409

    def __init__(self, message: str, rejections: list[dict], current_version: int):
        super().__init__(message, rejections)
        self.rejections = rejections
        self.current_version = current_version


class TransferStoreError(TransferError):
    """持久化写入失败；事务回滚后沿用原关系和结果。"""

    code = "write_failed"
    http_status = 503
