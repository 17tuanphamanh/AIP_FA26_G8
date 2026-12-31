"""Exact code-owned preview of a write action; do not obscure an invalid target."""
from app.domain.action import PARAMS_BY_ACTION, SOFTWARE_NAME, Action, param_ok
from app.domain.messages import (
    ACCOUNT_TYPE_TEXT,
    DEVICE_ID,
    RESOURCE_PATH,
    USER_ID,
    software_label,
)


def action_preview(action: Action, *, strict: bool = False) -> str | None:
    """Return None for unknown/incomplete/malformed Action. No generic fallback."""
    expected = PARAMS_BY_ACTION.get(action.type)
    p = action.params
    if (expected is None or set(p) != set(expected)
            or any(type(p[k]) is not spec.type for k, spec in expected.items())
            or not USER_ID.fullmatch(action.requested_for)):
        return None
    user = action.requested_for
    if action.type in {"renew_vpn_cert", "reissue_vpn_access", "install_software"}:
        device = str(p["device_id"])
        if not DEVICE_ID.fullmatch(device) or action.target != f"device:{device}":
            return None
        if action.type == "install_software":
            software = str(p["software_name"])
            if not SOFTWARE_NAME.fullmatch(software):
                return None
            return f"Cài {software_label(software)} ({software}) trên máy {device}, người sử dụng {user}."
        verb = "Gia hạn chứng chỉ VPN" if action.type == "renew_vpn_cert" else "Cấp lại quyền truy cập VPN"
        return f"{verb} cho máy {device}, người sử dụng {user}."
    if action.type in {"reset_password", "unlock_account"}:
        account = ACCOUNT_TYPE_TEXT.get(str(p["account_type"]))
        if account is None or action.target != f"user:{user}":
            return None
        if action.type == "reset_password":
            return f"Đặt lại mật khẩu tài khoản {account} của {user}. Thông tin đăng nhập cũ có thể không còn hiệu lực."
        return f"Mở khóa tài khoản {account} của {user}."
    if action.type in {"grant_permission", "extend_permission"}:
        resource = str(p["resource_path"])
        days = p["duration_days"]
        if not RESOURCE_PATH.fullmatch(resource) or action.target != f"folder:{resource}" or not param_ok("duration_days", days):
            return None
        if action.type == "extend_permission":
            if strict:
                level = action.facts.get("existing_permission_level")
                if not isinstance(level, str) or not param_ok("permission_level", level):
                    return None
                return f"Gia hạn quyền {level} hiện có thêm {days} ngày cho {user} tại thư mục {resource}."
            return f"Gia hạn quyền hiện có thêm {days} ngày cho {user} tại thư mục {resource}."
        level = p["permission_level"]
        if not param_ok("permission_level", level):
            return None
        return f"Cấp quyền {level} trong {days} ngày cho {user} tại thư mục {resource}."
    return None
