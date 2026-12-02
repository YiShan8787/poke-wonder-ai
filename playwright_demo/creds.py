"""讀取遊戲帳密：先看環境變數 POKE_USER / POKE_PASS，沒有的話讀同資料夾的 .env（不上傳 Git）。

.env 格式：
    POKE_USER=你的帳號
    POKE_PASS=你的密碼
"""
import os

_ENV_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")


def _read_env_file() -> dict:
    vals = {}
    try:
        with open(_ENV_FILE, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return vals


def get_credentials() -> tuple[str, str]:
    """回傳 (帳號, 密碼)；都沒設定時回傳空字串。"""
    file_vals = _read_env_file()
    user = os.environ.get("POKE_USER") or file_vals.get("POKE_USER", "")
    password = os.environ.get("POKE_PASS") or file_vals.get("POKE_PASS", "")
    return user, password
