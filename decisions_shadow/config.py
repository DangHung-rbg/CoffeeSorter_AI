"""Cấu hình của nhánh shadow: file JSON RIÊNG (không nằm trong data/settings.json), được kiểm từng khóa.

File chỉ ghi TÊN biến môi trường của key (`api_key_env`, và tên đó chỉ được là OPENAI_API_KEY), không bao giờ ghi key.
Khóa lạ, hay một khóa ghi hai lần, bị từ chối để không có lỗi gõ nhầm nào lặng lẽ bị bỏ qua.
"""

import copy
import hashlib
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path

OPENAI_ENDPOINT = "https://api.openai.com/v1/decisions"
# Đúng một dạng: http://127.0.0.1:<cổng>/v1/decisions, cổng 1-65535 viết không có số 0 ở đầu.
MOCK_ENDPOINT = re.compile(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/v1/decisions")
# Tên biến môi trường của key là cố định: một cấu hình sửa tay không được trỏ client http sang key của dịch vụ khác
# (HF, Roboflow, W&B... nằm ở phạm vi User trên máy này) rồi gửi key đó làm Bearer tới api.openai.com.
API_KEY_ENV = "OPENAI_API_KEY"
# Code chỉ có biến thể x1 (crop gốc), nên lần gửi thứ hai của một hạt là gửi lại đúng crop đó: client http chỉ nhận 1.
MAX_SENDS_PER_FRUIT = 1
# Tên khóa JSON trông như vậy mới được chép vào câu báo "khóa ghi hai lần"; tên lạ thì không chép.
KEY_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")

DEFAULT_CONFIG = {
    "schema_version": 1,
    "enabled": False,
    "mode": "shadow",
    "client": "fake",
    "endpoint": "https://api.openai.com/v1/decisions",
    "mock_endpoint": "http://127.0.0.1:8765/v1/decisions",
    "model": "gpt-6-luna",
    "api_key_env": "OPENAI_API_KEY",
    "network": {
        "allow_network": False,
        "allowed_hosts": ["api.openai.com"],
        "approval_file": "",
        "approval_sha256": "",
        "allow_hardware_sessions": False,
    },
    "decision_schema_file": "decisions_shadow/schema/coffee_decisions_v1.json",
    "decision_schema_sha256": "",
    "timeouts": {"connect_s": 3.0, "read_s": 10.0, "job_deadline_s": 30.0},
    "retry": {"max_attempts": 2, "backoff_base_s": 1.0, "backoff_cap_s": 8.0, "jitter_fraction": 0.25,
              "honor_retry_after": True, "retry_on_timeout": True},
    "queue": {"max_size": 32, "workers": 2},
    "breaker": {"consecutive_failures": 5, "cooldown_s": 60.0},
    "budget": {"max_requests_per_run": 200, "max_requests_per_day": 1000, "max_estimated_usd_per_day": 1.0,
               "usd_per_million_input_tokens": 0.10, "max_tokens_per_request_estimate": 2000, "lock_wait_s": 5.0,
               "max_sends_per_fruit": 1},
    "stability": {"min_frames": 3, "max_candidates_per_track": 8, "keep_s": 2.0},
    "crop": {"margin_fraction": 0.15, "min_side_px": 60, "border_px": 2, "min_detector_conf": 0.6,
             "max_neighbour_overlap": 0.10, "min_sharpness": 0.0, "gray_mean_range": [20, 235],
             "upscale_factor": 1, "detail": None},
    "thresholds": {
        "is_coffee": {"true_min": 0.80, "false_max": 0.20},
        "is_husk_intact": {"true_min": 0.80, "false_max": 0.20},
        "is_dry": {"true_min": 0.70, "false_max": 0.30},
        "is_damaged": {"true_min": 0.70, "false_max": 0.30},
        "has_mold": {"true_min": 0.70, "false_max": 0.30},
        "appearance_class": {"confidence_min": 0.60, "level_prob_min": 0.70, "level_margin_min": 0.15},
    },
    "dedup": {"ttl_s": 1.0, "adjacent_lanes": True, "require_predicted": True, "phash_max_hamming": 6,
              "action": "mark_only"},
    "observer": {"max_errors": 10},
    "sources": {"refuse_sealed_prefix": "kiem-tra-"},
    "output": {"save_sent_crops": True},
    "prompt_cache_options": None,
    "safety_identifier": None,
}

CLIENTS = ("fake", "mock", "http")
PREDICATES = ("is_coffee", "is_husk_intact", "is_dry", "is_damaged", "has_mold")


class ConfigError(ValueError):
    """Cấu hình shadow dùng không được; nội dung là câu báo cho người chạy."""


class DuplicateKeyError(ValueError):
    """Một object JSON có cùng một khóa hai lần: json.loads giữ giá trị SAU, còn người đọc file từ trên xuống thấy giá
    trị ĐẦU. File như vậy không được dùng (cấu hình, file duyệt, upload manifest)."""

    def __init__(self, key):
        super().__init__(key)
        self.key = key

    @property
    def name(self):
        """Tên khóa để báo, chỉ khi nó trông như một tên khóa thường: không chép một chuỗi lạ nào ra log."""
        return repr(self.key) if KEY_NAME.fullmatch(self.key) else "(tên lạ)"


def unique_keys(pairs):
    """object_pairs_hook của json.loads: DuplicateKeyError khi một object (ở bất kỳ mức nào) có một khóa hai lần."""
    data = {}
    for key, value in pairs:
        if key in data:
            raise DuplicateKeyError(key)
        data[key] = value
    return data


@dataclass(frozen=True)
class ShadowConfig:
    data: dict
    sha256: str  # của cấu hình sau khi trộn với mặc định (JSON chuẩn hóa)
    path: str | None

    def __getitem__(self, key):
        return self.data[key]


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _merge(base, override, path):
    for key, value in override.items():
        where = f"{path}.{key}" if path else key
        if key not in base:
            raise ConfigError(f"Khóa lạ trong cấu hình shadow: {where}")
        if isinstance(base[key], dict) and key not in ("prompt_cache_options",):
            if not isinstance(value, dict):
                raise ConfigError(f"{where} phải là một object JSON.")
            _merge(base[key], value, where)
        else:
            base[key] = value


def _number(value, where, low=None, high=None, integer=False, allow_zero=True):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ConfigError(f"{where} phải là một số.")
    if integer and int(value) != value:
        raise ConfigError(f"{where} phải là số nguyên.")
    if low is not None and value < low or high is not None and value > high or (not allow_zero and value == 0):
        raise ConfigError(f"{where} nằm ngoài khoảng cho phép.")


def mock_port(endpoint):
    """Cổng của mock_endpoint, hoặc None nếu chuỗi không đúng hẳn dạng http://127.0.0.1:<cổng 1-65535>/v1/decisions."""
    match = MOCK_ENDPOINT.fullmatch(endpoint) if isinstance(endpoint, str) else None
    port = int(match.group(1)) if match else None
    return port if port is not None and 1 <= port <= 65535 else None


def validate(data):
    if isinstance(data["schema_version"], bool) or data["schema_version"] != 1:
        raise ConfigError("schema_version của cấu hình shadow phải là 1.")
    if data["mode"] != "shadow":
        raise ConfigError("mode chỉ được là \"shadow\": nhánh này không bao giờ điều khiển máy.")
    if not isinstance(data["enabled"], bool):
        raise ConfigError("enabled phải là true hoặc false.")
    if data["client"] not in CLIENTS:
        raise ConfigError(f"client phải là một trong {CLIENTS}.")
    if data["endpoint"] != OPENAI_ENDPOINT:
        raise ConfigError("endpoint chỉ được là https://api.openai.com/v1/decisions.")
    if mock_port(data["mock_endpoint"]) is None:
        raise ConfigError("mock_endpoint phải đúng dạng http://127.0.0.1:<cổng 1-65535>/v1/decisions.")
    if not isinstance(data["model"], str) or not data["model"]:
        raise ConfigError("model phải là một chuỗi.")
    if data["api_key_env"] != API_KEY_ENV:
        # Không bao giờ chép giá trị vào câu báo: người gõ nhầm có thể đã dán chính key vào đây.
        if isinstance(data["api_key_env"], str) and data["api_key_env"].startswith("sk-"):
            raise ConfigError("api_key_env có vẻ là key thật; chỉ ghi tên biến môi trường.")
        raise ConfigError(f"api_key_env chỉ được là \"{API_KEY_ENV}\": tên biến của key là cố định, để cấu hình không "
                          "trỏ được sang key của dịch vụ khác.")
    network = data["network"]
    for key in ("allow_network", "allow_hardware_sessions"):
        if not isinstance(network[key], bool):
            raise ConfigError(f"network.{key} phải là true hoặc false.")
    if network["allowed_hosts"] != ["api.openai.com"]:
        raise ConfigError("network.allowed_hosts chỉ được là [\"api.openai.com\"].")
    for key in ("approval_file", "approval_sha256"):
        if not isinstance(network[key], str):
            raise ConfigError(f"network.{key} phải là chuỗi.")
    t = data["timeouts"]
    _number(t["connect_s"], "timeouts.connect_s", 0.1, 60)
    _number(t["read_s"], "timeouts.read_s", 0.1, 120)
    _number(t["job_deadline_s"], "timeouts.job_deadline_s", 1, 600)
    r = data["retry"]
    _number(r["max_attempts"], "retry.max_attempts", 1, 2, integer=True)
    _number(r["backoff_base_s"], "retry.backoff_base_s", 0, 60)
    _number(r["backoff_cap_s"], "retry.backoff_cap_s", 0, 300)
    _number(r["jitter_fraction"], "retry.jitter_fraction", 0, 1)
    for key in ("honor_retry_after", "retry_on_timeout"):
        if not isinstance(r[key], bool):
            raise ConfigError(f"retry.{key} phải là true hoặc false.")
    _number(data["queue"]["max_size"], "queue.max_size", 1, 4096, integer=True)
    _number(data["queue"]["workers"], "queue.workers", 1, 8, integer=True)
    _number(data["breaker"]["consecutive_failures"], "breaker.consecutive_failures", 1, 1000, integer=True)
    _number(data["breaker"]["cooldown_s"], "breaker.cooldown_s", 0, 3600)
    b = data["budget"]
    for key in ("max_requests_per_run", "max_requests_per_day", "max_tokens_per_request_estimate",
                "max_sends_per_fruit"):
        _number(b[key], f"budget.{key}", 0, 10**7, integer=True)
    if data["client"] == "http" and b["max_sends_per_fruit"] != MAX_SENDS_PER_FRUIT:
        raise ConfigError(f"budget.max_sends_per_fruit chỉ được là {MAX_SENDS_PER_FRUIT} khi client là \"http\": code "
                          "chỉ có biến thể x1, nên lần gửi thứ hai của một hạt là gửi lại đúng crop đó.")
    for key in ("max_estimated_usd_per_day", "usd_per_million_input_tokens"):
        _number(b[key], f"budget.{key}", 0, 10**6)
    # Chờ khóa của thư mục trạng thái tối đa 10 s: một khóa sót không được giữ worker lâu hơn hạn drain của replay.
    _number(b["lock_wait_s"], "budget.lock_wait_s", 0, 10)
    s = data["stability"]
    _number(s["min_frames"], "stability.min_frames", 1, 30, integer=True)
    _number(s["max_candidates_per_track"], "stability.max_candidates_per_track", 1, 64, integer=True)
    _number(s["keep_s"], "stability.keep_s", 0, 60)
    c = data["crop"]
    _number(c["margin_fraction"], "crop.margin_fraction", 0, 1)
    _number(c["min_side_px"], "crop.min_side_px", 0, 2000)
    _number(c["border_px"], "crop.border_px", 0, 200)
    _number(c["min_detector_conf"], "crop.min_detector_conf", 0, 1)
    _number(c["max_neighbour_overlap"], "crop.max_neighbour_overlap", 0, 1)
    _number(c["min_sharpness"], "crop.min_sharpness", 0, 10**6)
    _number(c["upscale_factor"], "crop.upscale_factor", 1, 4, integer=True)
    gray = c["gray_mean_range"]
    if not (isinstance(gray, list) and len(gray) == 2):
        raise ConfigError("crop.gray_mean_range phải là [thấp, cao].")
    for value in gray:
        _number(value, "crop.gray_mean_range", 0, 255)
    if gray[0] >= gray[1]:
        raise ConfigError("crop.gray_mean_range: thấp phải nhỏ hơn cao.")
    if c["detail"] not in (None, "low", "high", "auto", "original"):
        raise ConfigError("crop.detail phải là null, low, high, auto hoặc original.")
    th = data["thresholds"]
    for name in PREDICATES:
        band = th.get(name)
        if not isinstance(band, dict) or set(band) != {"true_min", "false_max"}:
            raise ConfigError(f"thresholds.{name} phải có đúng true_min và false_max.")
        _number(band["true_min"], f"thresholds.{name}.true_min", 0, 1)
        _number(band["false_max"], f"thresholds.{name}.false_max", 0, 1)
        if band["false_max"] >= band["true_min"]:
            raise ConfigError(f"thresholds.{name}: false_max phải nhỏ hơn true_min.")
    ac = th["appearance_class"]
    for key in ("confidence_min", "level_prob_min", "level_margin_min"):
        _number(ac[key], f"thresholds.appearance_class.{key}", 0, 1)
    d = data["dedup"]
    _number(d["ttl_s"], "dedup.ttl_s", 0, 60)
    _number(d["phash_max_hamming"], "dedup.phash_max_hamming", 0, 64, integer=True)
    for key in ("adjacent_lanes", "require_predicted"):
        if not isinstance(d[key], bool):
            raise ConfigError(f"dedup.{key} phải là true hoặc false.")
    if d["action"] not in ("mark_only", "skip"):
        raise ConfigError("dedup.action phải là mark_only hoặc skip.")
    _number(data["observer"]["max_errors"], "observer.max_errors", 1, 10**6, integer=True)
    if not isinstance(data["sources"]["refuse_sealed_prefix"], str) or not data["sources"]["refuse_sealed_prefix"]:
        raise ConfigError("sources.refuse_sealed_prefix phải là chuỗi khác rỗng.")
    if not isinstance(data["output"]["save_sent_crops"], bool):
        raise ConfigError("output.save_sent_crops phải là true hoặc false.")
    cache = data["prompt_cache_options"]
    if cache is not None and cache != {"mode": "explicit"}:
        raise ConfigError("prompt_cache_options chỉ được là null hoặc {\"mode\": \"explicit\"}.")
    ident = data["safety_identifier"]
    if ident is not None and not (isinstance(ident, str) and 0 < len(ident) <= 128):
        raise ConfigError("safety_identifier phải là null hoặc chuỗi tối đa 128 ký tự.")
    if not isinstance(data["decision_schema_file"], str) or not isinstance(data["decision_schema_sha256"], str):
        raise ConfigError("decision_schema_file và decision_schema_sha256 phải là chuỗi.")


def build_config(override=None, path=None):
    data = copy.deepcopy(DEFAULT_CONFIG)
    if override:
        if not isinstance(override, dict):
            raise ConfigError("Cấu hình shadow phải là một object JSON.")
        _merge(data, override, "")
    validate(data)
    return ShadowConfig(data=data, sha256=sha256_text(canonical_json(data)), path=path)


def load_shadow_config(path):
    path = Path(path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
    except DuplicateKeyError as exc:
        raise ConfigError(f"Cấu hình shadow {path} có khóa {exc.name} ghi hai lần (JSON lấy giá trị sau, người đọc "
                          "thấy giá trị đầu): mỗi khóa chỉ được ghi một lần.")
    except (OSError, ValueError) as exc:
        raise ConfigError(f"Không đọc được cấu hình shadow {path}: {exc}")
    return build_config(raw, str(path))
