"""Cổng mở mạng (kế hoạch mục 7.2). Client http chỉ được tạo khi đủ cả 4 khóa:

1. cấu hình: enabled, client = "http", network.allow_network (và crop.upscale_factor = 1: code chỉ có biến thể x1;
   config.py cũng chỉ nhận budget.max_sends_per_fruit = 1 khi client là "http");
2. cờ dòng lệnh lúc chạy (không lưu lại): --decisions-client http --allow-network --allow-upload
   --confirmation SEND_CROPS_TO_OPENAI_DECISIONS;
3. file duyệt hợp lệ: sha256 khớp cấu hình, không khóa nào ghi hai lần, đúng kiểu từng khóa, đúng phạm vi, model,
   endpoint, sha của lược đồ và mapping, api_key_env = "OPENAI_API_KEY", nguồn được phép, crop_variants = ["x1"],
   max_sends_per_fruit = 1, có trần; với lô replay còn phải có upload manifest đã duyệt (--decisions-upload-manifest:
   sha256 khớp upload_manifest_sha256, không khóa nào ghi hai lần, số crop không vượt max_requests, clip đang chạy có
   trong manifest), và chỉ crop có trong manifest mới được gửi;
4. biến môi trường OPENAI_API_KEY có mặt. Tên biến cố định (API_KEY_ENV), không lấy từ cấu hình hay file duyệt.
Thiếu khóa nào thì client là NullDecisionsClient và mọi bản ghi ra review_required(network_disabled), kèm lý do.
--dry-run-upload không bao giờ mở mạng: luôn là client giả. Nguồn có tên bắt đầu bằng "kiem-tra-" (cố định, không
phân biệt hoa thường, như tools/replay.py) bị từ chối với MỌI client; sources.refuse_sealed_prefix chỉ THÊM được một
tiền tố nữa, không bỏ được tiền tố này.
"""

import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from .client import FakeDecisionsClient, NetworkDisabled, NullDecisionsClient
from .config import API_KEY_ENV, MAX_SENDS_PER_FRUIT, ConfigError, DuplicateKeyError, unique_keys

CONFIRMATION = "SEND_CROPS_TO_OPENAI_DECISIONS"
APPROVAL_SCOPE = "decisions_api_shadow_crop_upload"
CROP_VARIANT = "x1"  # biến thể duy nhất code có: crop gốc, không phóng to (crop.upscale_factor = 1)
# Tiền tố của clip kiểm tra niêm phong, như SEALED_PREFIX của tools/replay.py. Cố định: cấu hình chỉ thêm được tiền tố.
SEALED_PREFIX = "kiem-tra-"
HEX64 = re.compile(r"[0-9a-f]{64}")

# Kiểu của các khóa trong file duyệt (kế hoạch mục 7.6). Khóa có mặt mà sai kiểu là một vấn đề, và khi đó không khóa
# nào của file được dùng (trần, số lần gửi). Khóa không có trong bảng thì không được đọc tới.
APPROVAL_TYPES = {
    "schema_version": "count", "status": "text", "scope": "text", "approved_on": "text", "provider": "text",
    "endpoint": "text", "model": "text", "decision_schema_sha256": "text", "mapping_sha256": "text",
    "upload_manifest_sha256": "text", "sealed_prefix_refused": "text", "api_key_env": "text",
    "allowed_sources": "list", "crop_variants": "list", "required_flags": "list", "not_granted": "list",
    "max_sends_per_fruit": "count", "preflight_count": "count", "max_requests": "count", "max_usd": "number",
    **{key: "bool" for key in (
        "derived_crops_only", "raw_dataset_upload_allowed", "full_frames_allowed", "live_camera_allowed",
        "hardware_sessions_allowed", "app_file_sources_allowed", "test_bag_fruit_allowed",
        "coffee_v3_test_bag_never_sent", "test_media_allowed", "app_send_checkbox_required", "label_source_allowed",
        "actuator_control_granted", "machine_route_change", "training_approval_granted",
        "test_evaluation_approval_granted")},
}
KIND_TEXT = {"text": "một chuỗi", "list": "một danh sách", "bool": "true hoặc false",
             "count": "một số nguyên không âm", "number": "một số không âm"}
# Khóa bắt buộc ngoài các khóa đã có giá trị kiểm riêng (status, scope, model...): trần và chính sách gửi lại.
REQUIRED = ("crop_variants", "max_sends_per_fruit", "max_requests", "max_usd")


@dataclass(frozen=True)
class GateFlags:
    client: str | None = None  # ghi đè cấu hình: fake, mock, http
    allow_network: bool = False
    allow_upload: bool = False
    confirmation: str = ""
    approval_path: str | None = None
    upload_manifest_path: str | None = None  # upload-manifest.json đã duyệt (lô replay với client http)
    dry_run_upload: bool = False  # chỉ ghi các crop SẼ gửi; luôn dùng client giả


@dataclass(frozen=True)
class SourceInfo:
    kind: str  # "clip" (replay) hoặc "live_camera" (app)
    name: str | None = None
    sha256: tuple = ()  # sha256 của các file video của clip
    files: tuple = ()  # TÊN các file video của clip (chỉ so tên, không bao giờ mở file)


@dataclass
class GateReport:
    client: str
    network: bool
    reasons: list = field(default_factory=list)
    approval_sha256: str | None = None
    caps: dict = field(default_factory=dict)  # max_requests, max_usd, max_sends_per_fruit của file duyệt
    dry_run: bool = False
    upload_manifest: dict | None = None  # path, sha256, count của manifest đã duyệt (http)
    allowed_crop_sha256: frozenset | None = None  # sha256 các crop của manifest; không ghi ra JSON

    def to_json(self):
        data = {"client": self.client, "network": self.network, "reasons": list(self.reasons),
                "approval_sha256": self.approval_sha256, "caps": dict(self.caps), "dry_run": self.dry_run}
        if self.upload_manifest is not None:
            data["upload_manifest"] = dict(self.upload_manifest)
        return data


@dataclass(frozen=True)
class ApprovedManifest:
    path: str
    sha256: str
    count: int
    crop_sha256: frozenset


class SourceRefused(ConfigError):
    """Nguồn không bao giờ được đưa cho nhánh shadow (clip kiểm tra niêm phong), với bất kỳ client nào."""


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_json(path):
    """(sha256 của đúng các byte đã đọc, object JSON): băm và đọc cùng một lần đọc file. Một khóa ghi hai lần trong
    cùng một object là DuplicateKeyError: json.loads giữ giá trị sau, người duyệt đọc từ trên xuống thấy giá trị đầu."""
    data = Path(path).read_bytes()
    return hashlib.sha256(data).hexdigest(), json.loads(data.decode("utf-8"), object_pairs_hook=unique_keys)


def _duplicate_problem(what, exc):
    return (f"{what} có khóa {exc.name} ghi hai lần (JSON lấy giá trị sau, người duyệt đọc thấy giá trị đầu): mỗi khóa "
            "chỉ được ghi một lần")


def _kind_ok(value, kind):
    if kind == "text":
        return isinstance(value, str)
    if kind == "list":
        return isinstance(value, list)
    if kind == "bool":
        return isinstance(value, bool)
    if isinstance(value, bool):
        return False
    if kind == "count":
        return isinstance(value, int) and value >= 0
    return isinstance(value, (int, float)) and math.isfinite(value) and value >= 0


def sealed_problem(source, extra_prefix=None):
    """Lý do từ chối nếu tên nguồn hoặc tên một file của nó bắt đầu bằng "kiem-tra-", hay bằng tiền tố cấu hình thêm vào
    (`extra_prefix`, sources.refuse_sealed_prefix), không phân biệt hoa thường; None nếu không."""
    prefixes = (SEALED_PREFIX,) + ((str(extra_prefix).lower(),) if extra_prefix else ())
    for name in (source.name, *source.files):
        if name is None:
            continue
        for prefix in prefixes:
            if Path(str(name)).name.lower().startswith(prefix) or str(name).lower().startswith(prefix):
                return (f"{name} là clip KIỂM TRA niêm phong (tên bắt đầu bằng {prefix}): nhánh shadow Decisions không "
                        "bao giờ nhận nguồn này, với bất kỳ client nào.")
    return None


def check_approval(path, config, schema_sha, mapping_sha, source):
    """(file duyệt đã đọc và đúng kiểu, hoặc None; các vấn đề). Không đọc file nào khác ngoài file duyệt."""
    if not path:
        return None, ["thiếu file duyệt (--decisions-approval)"]
    path = Path(path)
    if not path.is_file():
        return None, [f"không có file duyệt {path}"]
    try:
        digest, approval = _load_json(path)
    except DuplicateKeyError as exc:
        return None, [_duplicate_problem("file duyệt", exc)]
    except (OSError, ValueError, RecursionError):
        return None, ["file duyệt không đọc được hoặc không phải JSON"]
    problems = []
    if digest != config["network"]["approval_sha256"]:
        problems.append("sha256 của file duyệt khác network.approval_sha256 trong cấu hình")
    if not isinstance(approval, dict):
        return None, problems + ["file duyệt phải là một object JSON"]
    wrong = [f"file duyệt: {key} phải là {KIND_TEXT[kind]}" for key, kind in APPROVAL_TYPES.items()
             if key in approval and not _kind_ok(approval[key], kind)]
    problems.extend(wrong)
    required = REQUIRED + (("allowed_sources", "upload_manifest_sha256") if source.kind == "clip" else ())
    missing = [key for key in required if key not in approval]
    if missing:
        problems.append(f"file duyệt thiếu {', '.join(missing)}")
    expect = {"status": "approved", "scope": APPROVAL_SCOPE, "provider": "OpenAI", "endpoint": "/v1/decisions",
              "model": config["model"], "decision_schema_sha256": schema_sha, "mapping_sha256": mapping_sha,
              "api_key_env": API_KEY_ENV}
    for key, value in expect.items():
        if approval.get(key) != value:
            problems.append(f"file duyệt: {key} phải là {value!r}")
    sends = approval.get("max_sends_per_fruit")
    if _kind_ok(sends, "count") and sends != MAX_SENDS_PER_FRUIT:
        problems.append(f"file duyệt: max_sends_per_fruit chỉ được là {MAX_SENDS_PER_FRUIT} (code chỉ có biến thể x1: "
                        "lần gửi thứ hai của một hạt là gửi lại đúng crop đó)")
    for key, value in (("label_source_allowed", False), ("actuator_control_granted", False),
                       ("test_media_allowed", False), ("derived_crops_only", True)):
        if approval.get(key) is not value:
            problems.append(f"file duyệt: {key} phải là {value}")
    variants = approval.get("crop_variants")
    if isinstance(variants, list) and variants != [CROP_VARIANT]:
        problems.append(f"file duyệt: crop_variants chỉ được là [{CROP_VARIANT!r}] (code chỉ có biến thể x1: crop "
                        "gốc, không phóng to, không gửi lại theo biến thể)")
    if source.kind == "clip":
        rows = approval.get("allowed_sources") if isinstance(approval.get("allowed_sources"), list) else []
        if any(not isinstance(row, dict) or not isinstance(row.get("sha256"), str) for row in rows):
            problems.append("file duyệt: mỗi dòng allowed_sources phải là object có sha256 (chuỗi)")
        allowed = {row["sha256"] for row in rows if isinstance(row, dict) and isinstance(row.get("sha256"), str)}
        if not source.sha256 or any(clip_sha not in allowed for clip_sha in source.sha256):
            problems.append("clip này không có trong allowed_sources của file duyệt")
    elif source.kind == "live_camera":
        if approval.get("live_camera_allowed") is not True:
            problems.append("file duyệt không cho camera thật (live_camera_allowed)")
    else:
        problems.append(f"nguồn lạ {source.kind!r}")
    return (None if wrong else approval), problems


def check_upload_manifest(path, approval, schema_sha, mapping_sha, source):
    """(ApprovedManifest hoặc None, các vấn đề). Lô replay với client http chỉ được gửi các crop có trong manifest mà
    chủ dự án đã duyệt (kế hoạch mục 7.2): sha256 của file khớp upload_manifest_sha256 của file duyệt, số crop không
    vượt max_requests, cùng lược đồ và mapping, biến thể x1, và clip đang chạy có trong manifest."""
    if not path:
        return None, ["thiếu --decisions-upload-manifest (bắt buộc với client http khi chạy clip)"]
    path = Path(path)
    if not path.is_file():
        return None, [f"không có upload manifest {path}"]
    try:
        digest, manifest = _load_json(path)
    except DuplicateKeyError as exc:
        return None, [_duplicate_problem("upload manifest", exc)]
    except (OSError, ValueError, RecursionError):
        return None, ["upload manifest không đọc được hoặc không phải JSON"]
    problems = []
    if approval is None or digest != approval.get("upload_manifest_sha256"):
        problems.append("sha256 của upload manifest khác upload_manifest_sha256 trong file duyệt")
    if not isinstance(manifest, dict) or not isinstance(manifest.get("crops"), list):
        return None, problems + ["upload manifest phải là object có danh sách crops"]
    crops = manifest["crops"]
    shas = [row.get("sha256") if isinstance(row, dict) else None for row in crops]
    if any(not isinstance(sha, str) or not HEX64.fullmatch(sha) for sha in shas):
        problems.append("upload manifest: mỗi crop phải có sha256 (64 ký tự hex)")
    if manifest.get("count") != len(crops) or isinstance(manifest.get("count"), bool):
        problems.append("upload manifest: count khác số crop trong danh sách")
    limit = approval.get("max_requests") if approval is not None else None
    if _kind_ok(limit, "count") and len(crops) > limit:
        problems.append(f"upload manifest có {len(crops)} crop, vượt max_requests = {limit} của file duyệt")
    for key, value in (("decision_schema_sha256", schema_sha), ("mapping_sha256", mapping_sha),
                       ("crop_variant", CROP_VARIANT)):
        if manifest.get(key) != value:
            problems.append(f"upload manifest: {key} phải là {value!r}")
    runs = manifest.get("runs") if isinstance(manifest.get("runs"), list) else []
    clips = {clip_sha for run in runs if isinstance(run, dict) and isinstance(run.get("clip_sha256"), list)
             for clip_sha in run["clip_sha256"] if isinstance(clip_sha, str)}
    if source.kind == "clip" and (not source.sha256 or any(clip_sha not in clips for clip_sha in source.sha256)):
        problems.append("clip này không có trong upload manifest (dry-run phải chạy đúng lệnh của lô)")
    if problems:
        return None, problems
    return ApprovedManifest(str(path), digest, len(crops), frozenset(shas)), []


def open_client(config, flags, source, schema_sha, mapping_sha, environ=None):
    """(client, GateReport). Nguồn niêm phong: SourceRefused, với mọi client. --dry-run-upload: luôn client giả.
    Client fake không cần khóa nào; mock chỉ nói chuyện với 127.0.0.1; http cần đủ 4 khóa."""
    refused = sealed_problem(source, config["sources"]["refuse_sealed_prefix"])
    if refused:
        raise SourceRefused(refused)
    choice = flags.client or config["client"]
    if flags.dry_run_upload:
        # Dry-run không bao giờ gửi: không đọc file duyệt, không đọc key, không nạp client mạng. Worker vẫn chọn crop,
        # mã hóa PNG và ghi đúng các crop SẼ gửi (sha256) vào upload manifest.
        note = (f"dry-run (--dry-run-upload): client {choice} được thay bằng client giả; không mở mạng, không gửi gì, "
                "chỉ ghi các crop SẼ gửi vào upload manifest")
        return FakeDecisionsClient(), GateReport("fake", False, [note], dry_run=True)
    if choice == "fake":
        return FakeDecisionsClient(), GateReport("fake", False)
    if choice == "mock":
        from .client_http import HttpDecisionsClient  # nạp muộn

        client = HttpDecisionsClient("mock", config["mock_endpoint"], connect_s=config["timeouts"]["connect_s"],
                                     read_s=config["timeouts"]["read_s"])
        return client, GateReport("mock", False)
    if choice != "http":
        return NullDecisionsClient([f"client lạ {choice!r}"]), GateReport("null", False, [f"client lạ {choice!r}"])
    reasons = []
    # Khóa 1: cấu hình.
    if not config["enabled"]:
        reasons.append("cấu hình: enabled = false")
    if config["client"] != "http":
        reasons.append("cấu hình: client khác \"http\"")
    if not config["network"]["allow_network"]:
        reasons.append("cấu hình: network.allow_network = false")
    if config["crop"]["upscale_factor"] != 1:
        reasons.append("cấu hình: crop.upscale_factor phải là 1 khi gửi thật (code chỉ có biến thể x1)")
    # Khóa 2: cờ lúc chạy. client "http" trong cấu hình chưa đủ: phải ghi rõ trên dòng lệnh.
    if flags.client != "http":
        reasons.append("thiếu cờ --decisions-client http")
    if not flags.allow_network:
        reasons.append("thiếu cờ --allow-network")
    if not flags.allow_upload:
        reasons.append("thiếu cờ --allow-upload")
    if flags.confirmation != CONFIRMATION:
        reasons.append(f"thiếu --confirmation {CONFIRMATION}")
    # Khóa 3: file duyệt, và với lô replay là upload manifest đã duyệt.
    approval, problems = check_approval(flags.approval_path, config, schema_sha, mapping_sha, source)
    reasons.extend(problems)
    caps = {}
    if approval is not None:
        caps = {key: approval.get(key) for key in ("max_requests", "max_usd", "max_sends_per_fruit")}
    manifest = None
    if source.kind == "clip":
        manifest, problems = check_upload_manifest(flags.upload_manifest_path, approval, schema_sha, mapping_sha,
                                                   source)
        reasons.extend(problems)
    manifest_info = None if manifest is None else {"path": manifest.path, "sha256": manifest.sha256,
                                                   "count": manifest.count}
    if reasons:
        approval_sha = None
        if approval is not None:
            try:
                approval_sha = sha256_file(flags.approval_path)  # chỉ để báo; cổng vẫn đóng
            except OSError:
                pass
        return NullDecisionsClient(reasons), GateReport("null", False, reasons, approval_sha, caps,
                                                        upload_manifest=manifest_info)
    # Qua khóa 3 thì sha256 của file duyệt đã đọc bằng đúng giá trị trong cấu hình.
    approval_sha = config["network"]["approval_sha256"]
    from .client_http import HttpDecisionsClient  # nạp muộn: chỉ sau khi qua cổng

    try:
        # Khóa 4: client đọc key từ OPENAI_API_KEY lúc tạo; thiếu thì NetworkDisabled. Tên biến là hằng API_KEY_ENV,
        # không bao giờ là một giá trị của cấu hình hay file duyệt.
        client = HttpDecisionsClient("http", config["endpoint"], connect_s=config["timeouts"]["connect_s"],
                                     read_s=config["timeouts"]["read_s"], api_key_env=API_KEY_ENV, environ=environ)
    except NetworkDisabled as exc:
        reasons = [str(exc)]
        return NullDecisionsClient(reasons), GateReport("null", False, reasons, approval_sha, caps,
                                                        upload_manifest=manifest_info)
    return client, GateReport("http", True, [], approval_sha, caps, upload_manifest=manifest_info,
                              allowed_crop_sha256=None if manifest is None else manifest.crop_sha256)
