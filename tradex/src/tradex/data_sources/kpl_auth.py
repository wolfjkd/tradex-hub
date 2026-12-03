"""开盘啦（KPL）账号登录 —— 用自有账号换取 UserID/Token（2026-12-03）。

为什么需要这一层
----------------
KPL 竞价榜（``MorningBiddingList``）强制鉴权，而凭据错误时上游**不做任何区分**
（``errcode=0`` + ``info=[]``，与"当天无数据"同形）。长期靠社区文档里的他人账号
Token 不可持续：对方改密码即失效，且不可用于对外发布。故此处直接用自有账号登录
换取 Token，配 ``KPL_PHONE`` / ``KPL_PASSWORD`` 即可自动续期。

接口形态（对照 App 6.3.20.0 抓包结论，本层独立实现）
----------------------------------------------------
- 主机：``applhb.longhuvip.com``（账号域，与行情域 apphwhq / apphis 分开）
- 动作：``c=Login2`` + ``a=LoginDo``（账号密码）
- 参数：``Phone`` / ``Password`` 均为 RSA 密文，``EncryptType=RSA``；
  密码超过 50 字符时 App 侧直接传明文（历史逻辑），此处照做
- 应答：``UserID`` / ``Token`` / ``EndTime``（令牌到期时间戳）

加密：PKCS#1 v1.5（App 同款），公钥为 App 内置登录公钥；纯 Python modexp 实现，
不引入 cryptography 依赖。密文用 ``base64.encodebytes``（76 字符折行 + 尾换行），
与 App 发出的报文一致 —— 少了这个折行上游会判参数错。
"""
from __future__ import annotations

import base64
import os
import random
from typing import Any

import requests

KPL_LOGIN_HOST = "https://applhb.longhuvip.com/w1/api/index.php"

# App 内置登录 RSA 公钥（X.509 SubjectPublicKeyInfo，Base64）
_RSA_PUB_B64 = (
    "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAyFNPWCzVAVxio7Gwir3B"
    "weI0aHuxBAu9e9HaoX+pnyyx9dK38iaDGRnkL0Ms5isF3nBCiZkzvix64CJ81woE"
    "W6PUHTd4w/xlsvtspca8WM++S/1YrFOpKst/FJVCvWZ7vwcxf530OZiwqchY/LHo"
    "cVzii7fwCV2i6ZIQH3uC7ksFHZanK+ah6nA6dUbEnUcHakMMsEKG/yZHPYsHu60W"
    "3SJy1i0mnjFDngAfejrWlv0qZjp57JFYcmh8I3a8maN/fis678rgkjAgZqF05bwL"
    "B2vb5eIS/WFFC9CQ8BWpbrZYlQ7IZ+8NvdX5DFSDel7t4/1dEXSd8zRP9ywkDhG4"
    "FwIDAQAB"
)


def _parse_spki(b64_body: str) -> tuple[int, int]:
    """解析 X.509 SPKI 内文里的 (n, e)（最小 DER 解析，免第三方依赖）。"""
    der = base64.b64decode(b64_body)

    def tlv(buf: bytes, pos: int) -> tuple[int, bytes, int]:
        tag = buf[pos]
        pos += 1
        length = buf[pos]
        pos += 1
        if length & 0x80:
            nbytes = length & 0x7F
            length = int.from_bytes(buf[pos:pos + nbytes], "big")
            pos += nbytes
        return tag, buf[pos:pos + length], pos + length

    _, body, _ = tlv(der, 0)                        # 外层 SEQUENCE
    _, _alg, idx = tlv(body, 0)                     # AlgorithmIdentifier
    _, bitstr, _ = tlv(body, idx)                   # BIT STRING（首字节为未用位数）
    _, rsa_seq, _ = tlv(bitstr[1:], 0)              # 内层 SEQUENCE
    _, n_bytes, idx2 = tlv(rsa_seq, 0)              # INTEGER modulus
    _, e_bytes, _ = tlv(rsa_seq, idx2)              # INTEGER exponent
    return int.from_bytes(n_bytes, "big"), int.from_bytes(e_bytes, "big")


_RSA_N, _RSA_E = _parse_spki(_RSA_PUB_B64)


def rsa_encrypt(text: str) -> str:
    """App 同款 RSA 加密：PKCS#1 v1.5 → Base64（76 字符折行 + 尾换行）。"""
    plain = str(text).encode("utf-8")
    k = (_RSA_N.bit_length() + 7) // 8  # 256
    if len(plain) > k - 11:
        raise ValueError(f"待加密内容过长（{len(plain)} > {k - 11}）")
    ps_len = k - len(plain) - 3
    ps = bytearray()
    while len(ps) < ps_len:  # PKCS#1：填充串不得含 0x00
        ps.extend(b for b in random.randbytes(ps_len - len(ps)) if b)
    em = b"\x00\x02" + bytes(ps[:ps_len]) + b"\x00" + plain
    cipher = pow(int.from_bytes(em, "big"), _RSA_E, _RSA_N)
    return base64.encodebytes(cipher.to_bytes(k, "big")).decode("ascii")


def _session() -> requests.Session:
    """登录会话（铁律：国内接口直连，禁读代理环境变量）。"""
    s = requests.Session()
    s.trust_env = False
    s.headers.update({
        "User-Agent": "Dalvik/2.1.0 (Linux; U; Android 14; V2178A Build/UP1A.231005.007)",
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
    })
    return s


def login_by_password(
    account: str,
    password: str,
    device_id: str = "",
    timeout: int = 20,
) -> dict[str, Any]:
    """账号密码登录，返回 ``{ok, user_id, token, endtime, username, raw}``。

    Args:
        account: 手机号（登录页以手机号为账号）。
        password: 明文密码（本层负责 RSA 加密）。
        device_id: 设备号；留空则沿用环境里的固定值（登录不校验其真实性）。

    Returns:
        dict：``ok`` 为 True 时含 ``user_id`` / ``token`` / ``endtime``。
        失败时 ``error`` 给出上游 errmsg，便于区分"密码错"与"网络错"。
    """
    account = str(account or "").strip()
    password = str(password or "").strip()
    if not account or not password:
        return {"ok": False, "error": "账号或密码为空"}

    if not device_id:
        device_id = os.getenv("KPL_DEVICE_ID", "").strip() or "d66474b3-fd78-3a95-a56d-76e29e765ea3"

    params = {
        "apiv": "w48",
        "VerSion": "6.3.20.0",
        "PhoneOSNew": "1",
        "Red": "0",
        "DeviceID": device_id,
        "UserID": "0",
        "Token": "0",
        "c": "Login2",
        "a": "LoginDo",
        "Phone": rsa_encrypt(account),
        # App 历史逻辑：密码超过 50 字符直接传明文
        "Password": password if len(password) > 50 else rsa_encrypt(password),
        "EncryptType": "RSA",
    }
    try:
        resp = _session().post(KPL_LOGIN_HOST, data=params, timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
    except Exception as e:  # 网络层失败与凭据错误必须分开报
        return {"ok": False, "error": f"请求失败：{type(e).__name__}: {e}"}

    errcode = str(payload.get("errcode", ""))
    user_id = str(payload.get("UserID") or "").strip()
    token = str(payload.get("Token") or "").strip()
    if errcode == "0" and user_id and token and user_id != "0":
        return {
            "ok": True,
            "user_id": user_id,
            "token": token,
            "endtime": str(payload.get("EndTime") or ""),
            "username": str(payload.get("UserName") or payload.get("Name") or ""),
            "raw": payload,
        }
    return {
        "ok": False,
        "error": payload.get("errmsg") or payload.get("Msg") or f"登录失败（errcode={errcode}）",
        "raw": payload,
    }
