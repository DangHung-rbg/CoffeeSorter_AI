"""Tracking, biểu quyết và giao thức; không phụ thuộc giao diện hay phần cứng."""

from collections import deque
from dataclasses import dataclass, field
import math
import numpy as np
import config


def route_from_probabilities(
    probabilities, observations=3, minimum=3, threshold=0.70, margin=0.15, groups=None
):
    """(nhóm của app, color ghi lại, điểm của nhóm dẫn đầu) từ phiếu cộng dồn của một hạt.

    groups=None (classifier 5 màu và classifier 3 nhóm, như trước nay): vectơ 5 màu theo config.COLORS; điểm nhóm U =
    xanh + vàng, R = đỏ, D = nâu + đen; color là màu cao nhất trong nhóm (hoặc trong cả năm màu nếu là X).
    groups=config.FOUR_GROUPS (classifier 4 nhóm): vectơ 4 nhóm U, R, D, V; mỗi ô là điểm của đúng một nhóm, V (vật
    khác) là một nhóm riêng; color là tên thay cho nhóm dẫn đầu (config.GROUP_SLOT).
    Cả hai cách: nhóm dẫn đầu thắng khi có đủ số lần quan sát, điểm tới ngưỡng và cách nhóm thứ hai đủ xa; không thì X.
    """
    p = np.asarray(probabilities, dtype=float)
    if groups is not None:
        groups = tuple(groups)
        if groups != config.FOUR_GROUPS:
            raise ValueError(f"Nhóm của vectơ xác suất phải là {', '.join(config.FOUR_GROUPS)}; nhận {groups}")
        if p.shape != (len(groups),) or not np.isfinite(p).all() or (p < 0).any() or p.sum() <= 0:
            raise ValueError(f"Xác suất phải có đúng {len(groups)} nhóm hợp lệ")
        p = p / p.sum()
        scores = {group: float(value) for group, value in zip(groups, p)}
    else:
        if p.shape != (5,) or not np.isfinite(p).all() or (p < 0).any() or p.sum() <= 0:
            raise ValueError("Xác suất phải có đúng 5 màu hợp lệ")
        p = p / p.sum()
        scores = {"U": float(p[0] + p[1]), "R": float(p[2]), "D": float(p[3] + p[4])}
    ranked = sorted(scores, key=scores.get, reverse=True)
    best = ranked[0]
    certain = (
        observations >= minimum
        and scores[best] >= threshold
        and scores[best] - scores[ranked[1]] >= margin
    )
    route = best if certain else "X"
    if groups is not None:
        return route, config.GROUP_SLOT[best], scores[best]
    members = {"U": [0, 1], "R": [2], "D": [3, 4]}.get(route, list(range(5)))
    color = config.COLORS[max(members, key=lambda i: p[i])]
    return route, color, scores[best]


def item_command(session, sequence, lane, route):
    """Lệnh ITEM cho ESP32. Giao thức COFFEE3 chỉ nhận U, D, R, X; nhóm V (vật khác) của app đi xuống bo thành D
    (config.BOARD_ROUTE: khối 2 đánh nó như quả khô)."""
    board = config.BOARD_ROUTE.get(route) if isinstance(route, str) else None
    if (
        not 0 < session < 2**32
        or not 0 < sequence < 2**32
        or lane not in range(1, config.NUM_LANES + 1)
        or board is None
    ):
        raise ValueError("Lệnh phân loại không hợp lệ")
    return f"<ITEM:{session}:{sequence}:{lane}:{board}>"


def iou(a, b):
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0, x2 - x1) * max(0, y2 - y1)
    area = lambda v: max(0, v[2] - v[0]) * max(0, v[3] - v[1])
    return inter / max(area(a) + area(b) - inter, 1e-9)


def lane_at(point, regions):
    """Số làn (từ 1) có vùng chứa điểm; 0 nếu điểm nằm ngoài mọi vùng."""
    x, y = point
    for number, polygon in enumerate(regions, 1):
        inside = False
        for (x1, y1), (x2, y2) in zip(polygon, polygon[1:] + polygon[:1]):
            if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
                inside = not inside
        if inside:
            return number
    return 0


@dataclass
class Track:
    id: int
    lane: int
    bbox: tuple
    missed: int = 0
    observations: int = 0
    probabilities: np.ndarray | None = None
    processed: bool = False
    crossed: bool = False

    def vote(self, p):
        """Phiếu cộng dồn (trung bình trượt), giữ đúng cỡ vectơ của classifier: 5 màu, hoặc 4 nhóm U, R, D, V (ô V
        là vật khác, cộng dồn riêng như mọi nhóm khác)."""
        p = np.asarray(p, dtype=float)
        self.probabilities = (
            p if self.probabilities is None else 0.5 * p + 0.5 * self.probabilities
        )
        self.observations += 1


class LaneTracker:
    """Ghép ID bằng IoU/khoảng cách, chỉ trong cùng làn."""

    def __init__(self, max_missing=8, max_distance=100):
        self.tracks = {}
        self.next_id = 1
        self.max_missing = max_missing
        self.max_distance = max_distance

    def update(self, detections, width, trigger_y, direction="down", lane_of=None):
        lane = lane_of or (
            lambda b: min(config.NUM_LANES, max(1, int(((b[0] + b[2]) / 2) / width * config.NUM_LANES) + 1))
        )
        center = lambda b: ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
        for t in self.tracks.values():
            t.missed += 1
            t.crossed = False
        pairs = []
        for i, (b, _) in enumerate(detections):
            for tid, t in self.tracks.items():
                if lane(b) != t.lane:
                    continue
                dist = math.dist(center(b), center(t.bbox))
                overlap = iou(b, t.bbox)
                if dist <= self.max_distance and (
                    overlap > 0.05 or dist <= self.max_distance * 0.5
                ):
                    pairs.append((1 - overlap + dist / self.max_distance, i, tid))
        used = set()
        assigned = {}
        for _, i, tid in sorted(pairs):
            if i in assigned or tid in used:
                continue
            assigned[i] = tid
            used.add(tid)
        output = []
        for i, (b, confidence) in enumerate(detections):
            if i in assigned:
                t = self.tracks[assigned[i]]
                old = center(t.bbox)[1]
                new = center(b)[1]
                t.crossed = (
                    (old < trigger_y <= new)
                    if direction == "down"
                    else (old > trigger_y >= new)
                )
                t.bbox = tuple(b)
                t.missed = 0
            else:
                t = Track(self.next_id, lane(b), tuple(b))
                self.next_id += 1
                self.tracks[t.id] = t
            output.append((t, float(confidence)))
        for tid in list(self.tracks):
            if self.tracks[tid].missed > self.max_missing:
                del self.tracks[tid]
        return output


# ---------------------------------------------------------------- tracker v2


class FrameClock:
    """Giờ chạy đều cho từng khung hình, tính từ giờ khung tới nơi và số thứ tự khung của camera.

    Camera chụp đều (khoảng 30 khung mỗi giây) nhưng khung tới máy tính lúc sớm lúc muộn: trên clip Camo, hai khung
    liền nhau có dấu thời gian cách nhau từ 2 tới 158 ms trong khi hạt vẫn đi đúng một bước. Tracker v2 tính quãng
    hạt đi được theo thời gian trôi qua, nên không dùng thẳng giờ tới nơi của từng khung: giờ ở đây tiến đúng
    (số khung camera đã qua) x (chu kỳ khung), với chu kỳ đo trên khoảng hai giây khung gần nhất, và chỉ được kéo
    rất nhẹ về phía giờ tới nơi để không trôi. Khi giờ tới nơi vượt giờ này quá STALL giây thì camera đã đứng
    hình thật, giờ nhảy theo. Không có số thứ tự khung thì trả lại đúng giờ được đưa vào.
    """

    NOMINAL = 1 / 30  # chu kỳ dùng khi chưa đo được
    WINDOW = 64  # số khung dùng để đo chu kỳ
    WARMUP = 16  # số khung camera phải qua trước khi tin hẳn chu kỳ đo được
    PULL = 0.05  # mỗi khung kéo về giờ tới nơi ngần này phần sai lệch
    STALL = 0.2  # giờ tới nơi vượt quá ngần này giây: camera đứng hình thật
    RESTART = 1.0  # giờ tới nơi lùi quá ngần này giây: nguồn hình mới

    def __init__(self):
        self.samples = deque(maxlen=self.WINDOW)
        self.period = self.NOMINAL
        self.time = self.index = self.when = None

    def at(self, when=None, index=None):
        """Giờ (giây) của khung hình có giờ tới nơi `when` và số thứ tự `index`; None nếu không có cả hai."""
        if index is None:
            return None if when is None else float(when)
        if when is None:
            return index * self.NOMINAL
        when = float(when)
        if self.index is not None and index > self.index and self.when - self.RESTART < when < self.when:
            when = self.when  # giờ tới nơi lùi một chút (đồng hồ thô, hai luồng): coi như tới cùng lúc khung trước
        if self.index is None or index <= self.index or when < self.when:
            # Khung đầu, hoặc nguồn hình mới (số khung quay lại, đồng hồ lùi hẳn): bắt đầu lại từ giờ tới nơi.
            self.samples.clear()
            self.period, self.time = self.NOMINAL, when
        else:
            frames = index - self.index
            self.time += frames * self.period
            error = when - self.time
            if error > self.STALL:
                self.samples.clear()
                self.time = when
            else:
                self.time += max(self.PULL * error, -0.5 * frames * self.period)
        self.index, self.when = index, when
        self.samples.append((index, when))
        (first_index, first_when), (last_index, last_when) = self.samples[0], self.samples[-1]
        frames = last_index - first_index
        if frames > 0 and last_when > first_when:
            weight = min(1.0, frames / self.WARMUP)
            self.period = weight * (last_when - first_when) / frames + (1 - weight) * self.period
        return self.time


@dataclass
class FruitTrack(Track):
    """Vết của tracker v2. Vị trí tính dọc chiều hạt chạy (px; càng lớn càng gần cuối làn), thời gian tính bằng giây."""

    cx: float = 0.0
    position: float = 0.0  # tâm của khung ước lượng (xem edges)
    seen: float = 0.0  # lúc thấy hạt lần gần nhất
    born: float = 0.0  # vị trí tâm lúc sinh ra
    born_cx: float = 0.0
    # Hai mép (dọc chiều chạy) của khung ƯỚC LƯỢNG: mép nào của khung detector đi đúng nhịp của hạt thì lấy mép đó,
    # mép nhảy lạc nhịp (khung dính thêm cuối làn, khung mờ kéo dài) được thay bằng mép cũ cộng bước vừa đi.
    edges: tuple = (0.0, 0.0)
    born_edges: tuple = (0.0, 0.0)  # hai mép khung lúc sinh ra
    mark: tuple = (0.0, 0.0)  # hai mép khung ước lượng ở bước rõ ràng gần nhất
    speed: float | None = None  # px/giây, đo từ chính vết này (trung bình trượt); None khi mới thấy một lần
    last_speed: float = 0.0  # px/giây của bước gần nhất
    drift: float = 0.0  # px/giây theo chiều ngang (trung bình trượt)
    hits: int = 1  # số lần detector thấy
    moves: int = 0  # số bước xuôi làn rõ ràng: cả khung ước lượng tiến thêm hơn một bán kính đứng yên
    anchor: tuple = (0.0, 0.0)  # (x, vị trí) chỗ vết bắt đầu đứng yên
    anchor_time: float = 0.0
    parked: bool = False  # đứng yên đủ lâu: khung sai cố định hoặc hạt kẹt
    predicted: bool = False  # lệnh phát theo vị trí dự đoán (hạt khuất ngay trước vạch)
    lanes: list = field(default_factory=list)  # làn của vài lần thấy gần nhất
    group: int = 0  # các vết cùng số nhóm là cùng một hạt; cả nhóm chỉ có một lệnh
    behind: bool = False  # vào nhóm khi nằm phía sau hạt của nhóm: có thể là một hạt thật đi sát đuôi
    parent: int = 0  # vết mà nó chạm vào lúc vào nhóm
    apart: int = 0  # số khung hình nó được thấy rõ, tách khỏi vết đó, khi cả hai cùng được thấy
    issued: bool = False  # chính vết này đã mang lệnh của nhóm
    retreat: bool = False  # bước gần nhất là lùi ngược làn (hạt nảy lên từ cuối làn)
    rested: bool = False  # sinh ra ngay trên chỗ một vật đã có lệnh đang nằm: vẫn là vật đó, dù nó lắc qua lại
    loose: bool = False  # bước duy nhất của vết nối qua các khung bị sót: lần thấy kế phải nằm đúng trên đường đó
    order: float = 0.0  # vị trí ước lượng lúc phát lệnh, để xếp thứ tự các lệnh cùng khung hình
    place: tuple | None = None  # khung của hạt lúc phát lệnh (khung vừa thấy, hoặc chỗ dự đoán nếu vết vừa khuất)


TRACK_KEYS = (
    "track_max_speed",
    "track_floor_speed",
    "track_speed_gain",
    "track_slack",
    "track_back",
    "track_lateral",
    "track_gap_seconds",
    "track_min_travel",
    "track_park_radius",
    "track_park_seconds",
    "track_park_keep_seconds",
    "track_coast_seconds",
    "track_weak_conf",
)


def track_value(source, key):
    """Giá trị một tham số tracker: số hữu hạn không âm (track_max_speed phải dương); sai thì trả None."""
    value = source.get(key, config.DEFAULTS[key])
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    if key == "track_max_speed" and value == 0:
        return None
    return float(value)


def shared(a, b, share, slack=0.0):
    """Hai khung (x1, y1, x2, y2) có nằm trên cùng một hạt không: chồng nhau theo chiều ngang ít nhất nửa bề ngang
    của khung hẹp hơn, và theo chiều dọc làn ít nhất `share` chiều dài của khung ngắn hơn (share = 0: chỉ cần
    chạm nhau; slack: cho hở tối đa ngần này px)."""
    across = min(a[2], b[2]) - max(a[0], b[0])
    along = min(a[3], b[3]) - max(a[1], b[1])
    if across < 0.5 * min(a[2] - a[0], b[2] - b[0]):
        return False
    if share <= 0:
        return along > -slack if slack else along > 0
    return along >= share * min(a[3] - a[1], b[3] - b[1])


class GateTracker:
    """Tracker v2: mỗi hạt đi qua vạch đúng một lệnh, theo thứ tự trong làn.

    Ghép khung hạt với vết
    - Ghép theo thời gian trôi qua và tốc độ đo được của chính hạt: hạt chỉ đi xuôi làn, trong một quãng không quá
      tốc độ x thời gian (có sàn cho hạt chậm, có trần cho mọi hạt). Khung chồng lên chỗ vết vừa đứng cũng là hạt
      đó (hạt nảy lùi ở cuối làn).
    - Xét từng mép khung chứ không chỉ tâm: khung của detector hay dài ra một phía (dính thêm cuối làn, dính một
      khung sai nằm sát hạt, vệt mờ), làm tâm nhảy trong khi mép phía kia vẫn đi đúng nhịp. Khung được nhận khi
      tâm hoặc một trong hai mép nằm trong tầm; vết giữ một khung ước lượng: mép đúng nhịp lấy theo detector, mép
      lạc nhịp lấy mép cũ cộng bước vừa đi. Vị trí, tốc độ, bước rõ ràng và lúc qua vạch đều tính trên khung đó.
    - Không khóa theo làn: tâm hạt nhảy qua lại hai vùng làn cạnh vách vẫn là một vết; làn của lệnh là làn chiếm
      đa số trong vài lần thấy gần nhất.
    - Khung mạnh (độ tin từ track_weak_conf trở lên) được ghép trước khung yếu; khung yếu chỉ nối vào vết đang
      chạy khi nằm gần chỗ vết dự đoán và vết mới khuất không quá hai khung xử lý (khung mờ không làm sống lại
      một vết đã mất hạt).
    - Vết mới thấy một lần rồi lỡ khung chỉ nhận khung nằm đúng chỗ cũ, hoặc một khung mạnh nằm thẳng phía trước
      (hạt mà detector thấy cách khung); bước nối qua khung sót như vậy phải được lần thấy kế xác nhận trên cùng
      đường thẳng. Vết mới có một bước mà đã lỡ vài khung không nhận khung nằm gần hơn hẳn chỗ nó dự đoán.
    - Vết đứng yên lâu (khung sai cố định, hạt kẹt) và vết chưa nhúc nhích chỉ giữ khung nằm ngay chỗ nó đứng, và
      được xét sau các vết đang chạy: hạt chạy ngang chỗ đó giữ khung của nó. Vết chưa có hai bước rõ ràng thì
      không được lấy khung ở chỗ một vết đứng yên (khung nhấp nháy không "đi" từ chỗ này sang chỗ khác).
    - Lượt hai: khung mạnh không vết nào nhận, nằm phía trước một vết đang chạy vừa mất khung, trong quãng mà
      hạt nhanh nhất đi được, là hạt của vết đó (hạt tăng tốc đột ngột, khung hình bị bỏ đúng lúc).

    Một hạt, nhiều vết
    - Vết sinh ra trên một khung chạm vào khung của một hạt đang được theo (hoặc chỗ hạt đó được dự đoán đang
      đứng khi nó vừa mất khung) là cùng hạt đó: khung sai bám theo hạt, khung thứ hai trên cùng hạt, vết bị
      đứt rồi sinh lại. Chúng vào chung một nhóm; cả nhóm chỉ phát một lệnh, mang phiếu của vết thấy hạt nhiều nhất.
      Chỉ xét trong hai lần thấy đầu của vết mới. Vết vào nhóm từ phía sau hạt mà sau đó được thấy rõ, tách khỏi
      hạt đó, ở 5 khung hình thì là một hạt thật đi sát đuôi: nó ra khỏi nhóm và có lệnh riêng.
    - Vết chưa có lệnh mà khung chồng hẳn (một phần ba chiều dài) lên khung của một hạt đã có lệnh, đang chạy,
      vừa thấy hoặc vừa khuất, là chính hạt đó. Hai nhóm tới hạn cùng một khung hình mà chồng lên nhau như vậy
      cũng chỉ có một lệnh.
    - Vết sinh ra trên chỗ một hạt đã phát lệnh đang nằm (đứng yên, hoặc khuất lúc đang lăn ngược lên) cũng là
      hạt đó: hạt lăn ngược lên trên vạch, nằm lại rồi lăn xuống không được đếm lần nữa.

    Phát lệnh
    - Lệnh phát khi một vết của nhóm được thấy ở sau vạch và nhóm có vết sinh ra trước vạch đã thật sự đi xuôi
      làn: khung ước lượng tiến rõ ràng ít nhất hai lần và đi được một quãng tối thiểu (ít nhất ba lần thấy).
      Ba lần thấy thẳng hàng cùng một tốc độ cũng tính, dù giữa lần đầu và lần hai detector sót vài khung.
      Khung sai đứng yên, khung chỉ co giãn một mép, khung nhấp nháy nhảy một lần và vết hết hạn không phát lệnh.
      Khi vết của chính hạt còn đang được thấy ở phía trên vạch (mép trước chưa chạm vạch) thì chờ nó tới: khung
      sai nằm trước mặt hạt không làm lệnh phát sớm.
    - Hạt đang chạy tới vạch rồi khuất trong một hai khung cuối được phát lệnh ở thời điểm dự đoán qua vạch, chỉ
      khi vết đã có hai bước xuôi làn, mới khuất không quá hai khung xử lý, lúc khuất còn cách vạch không quá
      track_coast_seconds giây đường, theo hướng đang bay nó vẫn ở làn của mình, và không vết nào khác của nhóm
      đang thấy hạt ở chỗ đó.
    Mọi quãng đường trong cấu hình là tỉ lệ chiều cao ảnh; tốc độ là số chiều cao ảnh mỗi giây.
    Giới hạn đã biết (đo trên clip thử, xem báo cáo): hạt mà detector chỉ thấy một hai lần thì không có lệnh (hạt
    bay hết làn trong bốn khung hình khi app đang bỏ khung, hạt mờ ở làn tối); hai hạt thật chạm đuôi nhau mà
    vết của một hạt sinh ra khi đã chạm hạt kia thì có thể chỉ có một lệnh; hạt nhanh bay hẳn ra khỏi làn giữa
    chừng khi app đang bỏ khung có thể nhận một lệnh dự đoán thừa; ba chỗ khung sai nằm thẳng hàng nhấp nháy
    đúng thứ tự từ trên xuống có thể thành một lệnh.
    """

    FRAME = 1 / 30  # giây cho mỗi lần gọi khi không có thời điểm của khung hình
    OVERLAP = 0.3  # IoU từ mức này trở lên với khung gần nhất của vết: cùng một hạt
    RECENT_LANES = 5  # làn của lệnh: đa số trong ngần này lần thấy gần nhất
    COAST_FRAMES = 2  # lệnh dự đoán chỉ phát khi hạt mới khuất không quá ngần này khung xử lý
    BOUNCE = 0.5  # hạt nảy ngược ở cuối làn không nhanh hơn ngần này lần tốc độ tối đa
    WEAK_FIT = 0.5  # khung yếu, hay một mép khung, đúng nhịp khi lệch dự đoán không quá slack + ngần này x quãng dự đoán
    TIGHT_FIT = 0.25  # như trên cho vết chưa đủ tin (bước nối qua khung sót, vết một bước đã lỡ vài khung)
    SAME_SPOT = 1 / 3  # hai khung chồng nhau ngần này chiều dài của khung ngắn hơn: cùng một hạt
    NEWCOMER = 2  # vết chỉ vào nhóm của hạt khác trong ngần này lần thấy đầu tiên; vết đã theo lâu là hạt riêng
    PROVEN = 5  # vết bám sau một hạt được thấy rõ, tách khỏi hạt đó, ở ngần này khung hình thì là một hạt riêng

    def __init__(self, settings=None):
        source = settings or {}
        self.rejected = []  # tham số sai kiểu trong cấu hình: dùng mặc định và báo lại
        for key in TRACK_KEYS:
            value = track_value(source, key)
            if value is None:
                self.rejected.append(key)
                value = float(config.DEFAULTS[key])
            setattr(self, key[len("track_"):], value)
        self.tracks = {}
        self.next_id = 1
        self.clock = None

    # ------------------------------------------------------------ ghép

    @staticmethod
    def _steps(t, edge):
        """Quãng tiến của mép sau, của tâm và của mép trước so với khung ước lượng của vết."""
        first, second = edge[0] - t.edges[0], edge[1] - t.edges[1]
        return first, (first + second) / 2, second

    def _pairs(self, detections, points, edges, now, height):
        top_speed, floor = self.max_speed * height, self.floor_speed * height
        slack, back = self.slack * height, self.back * height
        lateral, radius = self.lateral * height, self.park_radius * height
        pairs = []
        parked = [t.anchor for t in self.tracks.values() if t.parked]
        for i, (cx, position) in enumerate(points):
            weak = detections[i][1] < self.weak_conf
            # Khung nằm ngay chỗ một vết đứng yên: chỉ vết đó, hoặc một hạt đã rõ là đang chạy, được nhận.
            taken = any(abs(position - y) <= radius and abs(cx - x) <= radius for x, y in parked)
            for t in self.tracks.values():
                elapsed = max(now - t.seen, 1e-3)
                if not t.parked and elapsed > self.gap_seconds and t.missed:
                    continue  # vết đã phát lệnh được giữ lại để nhớ chỗ, không còn nhận khung
                if taken and not t.parked and t.moves < 2:
                    continue
                rank = 1
                steps = self._steps(t, edges[i])
                ahead, aside = steps[1], abs(cx - t.cx)
                still = t.moves == 0 and abs(t.position - t.born) <= radius and abs(t.cx - t.born_cx) <= radius
                if t.parked:
                    # Vết đứng yên chỉ nhận khung nằm ngay chỗ nó đã đứng, và nhận sau các vết đang chạy.
                    ahead, aside = position - t.anchor[1], abs(cx - t.anchor[0])
                    if abs(ahead) > radius or aside > radius:
                        continue
                    cost, rank = math.hypot(ahead, aside) + slack, 2
                elif t.speed is not None and still:
                    # Vết thấy vài lần mà chưa nhúc nhích (khung sai mới hiện): chỉ nhận khung nằm sát chỗ nó đứng,
                    # và như vết đứng yên, nó nhường khung cho hạt đang chạy ngang qua.
                    if abs(ahead) > radius or aside > radius:
                        continue
                    cost, rank = math.hypot(ahead, aside) + slack, 2
                elif t.speed is None and t.missed:
                    # Vết mới thấy một lần rồi lỡ khung: nhận khung nằm đúng chỗ cũ (chỗ hay nhấp nháy), hoặc một
                    # khung mạnh nằm thẳng phía trước trong tầm của hạt nhanh nhất (hạt được thấy cách khung).
                    if abs(ahead) <= radius and aside <= radius:
                        cost, rank = math.hypot(ahead, aside) + slack, 2
                    elif not weak and radius < ahead <= top_speed * elapsed + slack and aside <= slack:
                        cost = ahead + slack + 0.5 * top_speed * elapsed
                    else:
                        continue
                else:
                    if t.speed is None:
                        reach, expected, doubt = top_speed * elapsed, 0.0, top_speed
                    else:
                        reach = min(max(self.speed_gain * t.speed, floor), top_speed) * elapsed
                        expected, doubt = t.speed * elapsed, t.speed
                    fitting = [s for s in steps if -back <= s <= reach + slack] if aside <= lateral else []
                    if not fitting:
                        # Khung chồng lên chỗ vết vừa đứng là cùng một hạt, kể cả khi nó nảy lùi quá mức cho phép.
                        if iou(detections[i][0], t.bbox) < self.OVERLAP:
                            # Hạt đã phát lệnh rồi nảy ngược lên từ cuối làn: khung nằm ngay phía sau một vết đã
                            # phát lệnh, vừa thấy ở một hai khung trước, là chính hạt đó (xét sau mọi cách ghép
                            # thường). Nhờ vậy nó không thành hạt mới và không phát lệnh lần nữa khi lăn xuống lại.
                            bounce = self.BOUNCE * top_speed * elapsed + slack
                            if t.processed and t.missed < self.COAST_FRAMES and -bounce <= ahead < 0 and aside <= lateral:
                                pairs.append((weak, 4, -ahead, i, t.id))
                            continue
                        fitting = [ahead]
                    # Mép (hoặc tâm) nào đi sát nhịp của vết nhất thì đo độ lệch trên mép đó.
                    miss = math.hypot(min(abs(s - expected) for s in fitting), aside)
                    if t.speed is not None:
                        near = slack + self.TIGHT_FIT * expected
                        if t.loose and miss > near:
                            # Bước duy nhất của vết nối qua các khung bị sót: lần thấy kế phải nằm đúng trên
                            # đường thẳng đó thì mới tin.
                            continue
                        if t.moves < 2 and t.missed >= 2 and max(fitting) < expected - near:
                            # Vết mới có một bước mà đã lỡ vài khung: hạt chạy xuôi làn chỉ nhanh dần, nên khung
                            # nằm gần hơn hẳn chỗ dự đoán không phải hạt của vết này (vết cũ vớ lấy hạt khác).
                            continue
                        if weak and (t.missed > self.COAST_FRAMES or miss > slack + self.WEAK_FIT * expected):
                            # Khung yếu (khung sai cố định, vệt mờ) chỉ nối được vào vết đang chạy khi nằm gần
                            # chỗ vết dự đoán, và chỉ khi vết mới khuất một hai khung: nó không kéo vết đi chỗ
                            # khác và không làm sống lại một vết đã mất hạt từ lâu.
                            continue
                        if t.missed > self.COAST_FRAMES:
                            rank = 3  # vết khuất đã lâu được xét sau các chỗ đứng yên: dự đoán của nó kém tin
                    # Vết càng lâu chưa thấy hoặc càng nhanh thì dự đoán càng kém tin, nên vết vừa thấy ở khung
                    # trước được ưu tiên giữ hạt của nó.
                    cost = miss + slack + 0.5 * doubt * elapsed
                    if t.moves and not t.missed and miss <= slack:
                        # Vết đang chạy, vừa thấy ở khung xử lý trước, và khung hạt rơi đúng chỗ dự đoán: nó giữ
                        # hạt của nó trước mọi vết khác (vết đứng yên, vết cũ, vết mới chưa rõ).
                        rank = 0
                # Khung mạnh được ghép hết rồi mới tới khung yếu: khung sai mờ nằm cạnh hạt không tranh được vết
                # của hạt khi chính hạt cũng được thấy rõ.
                pairs.append((weak, rank, cost, i, t.id))
        return pairs

    def _rescue(self, detections, points, edges, assigned, used, now, height):
        """Lượt hai: khung mạnh chưa ai nhận, nằm phía trước một vết đang chạy vừa mất khung, trong quãng hạt nhanh
        nhất đi được, là hạt của vết đó."""
        top_speed, slack = self.max_speed * height, self.slack * height
        back, lateral = self.back * height, self.lateral * height
        pairs = []
        for i, (cx, _) in enumerate(points):
            if i in assigned or detections[i][1] < self.weak_conf:
                continue
            for t in self.tracks.values():
                elapsed = max(now - t.seen, 1e-3)
                if t.id in used or t.parked or t.moves < 2 or elapsed > self.gap_seconds:
                    continue
                steps = self._steps(t, edges[i])
                if abs(cx - t.cx) > lateral or not any(-back <= s <= top_speed * elapsed + slack for s in steps):
                    continue
                pairs.append((min(abs(s - t.speed * elapsed) for s in steps), i, t.id))
        for _, i, tid in sorted(pairs):
            if i not in assigned and tid not in used:
                assigned[i] = tid
                used.add(tid)

    # ------------------------------------------------------------ cập nhật

    def _advance(self, t, box, cx, edge, now, height):
        """Vết t nhận khung mới: cập nhật khung ước lượng, tốc độ, số bước rõ ràng và trạng thái đứng yên."""
        slack, radius = self.slack * height, self.park_radius * height
        elapsed = max(now - t.seen, 1e-3)
        first, centre, second = self._steps(t, edge)
        step, estimate = centre, edge
        crossing_gap = t.speed is None and t.missed > 1 and centre > radius  # missed đã được cộng 1 ở khung này
        if t.speed is not None:
            expected = t.speed * elapsed
            tolerance = slack + self.WEAK_FIT * expected
            fine = abs(first - expected) <= tolerance, abs(second - expected) <= tolerance
            if fine[0] and not fine[1]:
                step, estimate = first, (edge[0], t.edges[1] + first)
            elif fine[1] and not fine[0]:
                step, estimate = second, (t.edges[0] + second, edge[1])
        # Một bước đo được không vượt quá tốc độ tối đa: hai khung hình tới sát nhau không làm tốc độ vọt lên.
        pace = min(step / elapsed, self.max_speed * height)
        sideways = (cx - t.cx) / elapsed
        t.drift = sideways if t.speed is None else 0.5 * (t.drift + sideways)
        t.last_speed = max(0.0, pace)
        t.speed = max(0.0, pace if t.speed is None else 0.5 * (t.speed + pace))
        t.hits += 1
        t.retreat = step <= -radius
        if t.loose and t.moves:
            t.loose = False  # lần thấy này nằm đúng trên đường đã đoán: bước nối qua khung sót được xác nhận
        if min(estimate[0] - t.mark[0], estimate[1] - t.mark[1]) >= radius:
            # Một bước rõ ràng: cả mép trước lẫn mép sau của khung ước lượng đã tiến hơn bán kính đứng yên.
            t.moves += 1
            t.mark = estimate
            if crossing_gap:
                t.loose = True
        t.missed = 0
        position = (estimate[0] + estimate[1]) / 2
        if abs(position - t.anchor[1]) > radius or abs(cx - t.anchor[0]) > radius:
            t.anchor, t.anchor_time = (cx, position), now
        elif now - t.anchor_time >= self.park_seconds:
            t.parked = True
        t.bbox, t.cx, t.position, t.edges, t.seen = tuple(box), cx, position, estimate, now

    def _adopt(self, t, earlier, now, height):
        """Vết t vừa có bước đầu tiên: một vết mới thấy một lần, nằm đúng trên đường thẳng kéo ngược về phía sau với
        cùng tốc độ, là lần thấy sớm hơn của chính hạt này (detector sót các khung ở giữa)."""
        slack, radius = self.slack * height, self.park_radius * height
        best = None
        for u in self.tracks.values():
            if u is t or u.hits != 1 or u.parked or u.processed or not u.missed or u.seen >= earlier[1]:
                continue
            gap = earlier[1] - u.seen
            expected = t.speed * gap
            behind = earlier[0] - u.position
            if behind <= radius or abs(u.cx - earlier[2]) > slack:
                continue
            miss = abs(behind - expected)
            if miss <= slack + self.TIGHT_FIT * expected and (best is None or miss < best[0]):
                best = (miss, u)
        if best is None:
            return
        u = best[1]
        t.born, t.born_cx, t.born_edges = u.born, u.born_cx, u.born_edges
        t.moves += 1
        t.hits += 1
        if u.probabilities is not None:
            # Phiếu của lần thấy sớm hơn được tính như lần thấy đầu tiên của vết này.
            mine = t.probabilities
            t.probabilities = u.probabilities if mine is None else 0.5 * mine + 0.5 * u.probabilities
            t.observations += u.observations
        del self.tracks[u.id]

    def _join(self, t, now, height, sign, born):
        """Vết t vừa sinh ra: vào nhóm của hạt mà khung của nó chạm vào (xem phần "Một hạt, nhiều vết")."""
        slack = self.slack * height
        for other in self.tracks.values():
            if other is t or other.group == t.group:
                continue
            rested = False
            if not other.missed:
                # Hạt đang được theo ở chính khung hình này: khung thứ hai chạm vào khung của nó.
                same = other.moves >= 2 and not other.parked and shared(t.bbox, other.bbox, 0)
            elif other.parked or now - other.seen > self.gap_seconds:
                # Hạt đã phát lệnh đang nằm lại (đứng yên, hoặc khuất lúc đang lăn ngược lên): vết mới mọc ngay
                # trên chỗ nó nằm là chính nó.
                same = (
                    born
                    and other.processed
                    and (other.moves >= 2 or other.rested)
                    and shared(t.bbox, other.bbox, self.SAME_SPOT)
                )
                rested = same
            else:
                # Hạt vừa mất khung: khung mới chạm vào chỗ nó được dự đoán đang đứng, hoặc chồng lên chỗ nó vừa đứng.
                shift = sign * (other.speed or 0.0) * (now - other.seen)
                x1, y1, x2, y2 = other.bbox
                same = other.moves >= 2 and (
                    shared(t.bbox, (x1, y1 + shift, x2, y2 + shift), 0, slack)
                    or shared(t.bbox, other.bbox, self.SAME_SPOT)
                )
            if same:
                t.group = other.group
                t.processed = other.processed
                t.behind = t.position < other.position + (other.speed or 0.0) * (now - other.seen)
                t.parent, t.apart, t.rested = other.id, 0, rested
                return

    def _place(self, t, now, sign):
        """Khung của vết lúc này: khung vừa thấy, hoặc khung dự đoán nếu nó mới khuất một hai khung; None nếu lâu hơn."""
        if not t.missed:
            return t.bbox
        if t.missed > self.COAST_FRAMES or now - t.seen > self.gap_seconds or t.speed is None:
            return None
        shift = sign * t.speed * (now - t.seen)
        x1, y1, x2, y2 = t.bbox
        return (x1, y1 + shift, x2, y2 + shift)

    def _absorb(self, done, now, sign):
        """Vết chưa có lệnh mà khung chồng hẳn lên khung của một hạt đã có lệnh (đang chạy, vừa thấy hoặc vừa
        khuất) là chính hạt đó: vào nhóm của nó, không phát lệnh nữa. Trả về các vết vừa bị gộp."""
        merged = []
        for p in done:
            if p.parked or p.moves < 2:
                continue  # chỗ đứng yên không phải hạt đang chạy; nó không gộp hạt khác
            place = self._place(p, now, sign)
            if place is None:
                continue
            for t in self.tracks.values():
                if t is p or t.processed or t.parked or t.group == p.group or (t.missed and p.missed):
                    continue
                mine = self._place(t, now, sign)
                if mine is not None and shared(mine, place, self.SAME_SPOT):
                    t.group, t.processed, t.behind = p.group, True, False
                    merged.append(t)
        return merged

    # ------------------------------------------------------------ một khung hình

    def update(self, detections, width, height, trigger_y, direction="down", lane_of=None, when=None):
        """Trả về (các vết thấy ở khung này kèm độ tin của detector, các vết phải phát lệnh ngay bây giờ)."""
        lane = lane_of or (
            lambda b: min(config.NUM_LANES, max(1, int(((b[0] + b[2]) / 2) / width * config.NUM_LANES) + 1))
        )
        sign = 1.0 if direction == "down" else -1.0
        gate = sign * trigger_y
        if when is None:
            now = 0.0 if self.clock is None else self.clock + self.FRAME
        else:
            now = float(when)
            if self.clock is not None and now < self.clock:
                self.tracks.clear()  # đồng hồ lùi (nguồn hình mới): vết cũ không còn nghĩa
        self.clock = now
        points = [((b[0] + b[2]) / 2, sign * (b[1] + b[3]) / 2) for b, _ in detections]
        edges = [tuple(sorted((sign * b[1], sign * b[3]))) for b, _ in detections]

        # 1. Mọi cặp (khung hạt, vết) ghép được, kèm giá: lệch so với dự đoán + độ kém tin của dự đoán.
        assigned, used = {}, set()
        for _, _, _, i, tid in sorted(self._pairs(detections, points, edges, now, height)):
            if i in assigned or tid in used:
                continue
            assigned[i] = tid
            used.add(tid)
        self._rescue(detections, points, edges, assigned, used, now, height)

        # 2. Cập nhật vết được ghép, sinh vết mới cho khung hạt còn lại.
        for t in self.tracks.values():
            t.missed += 1
            t.crossed = False
        output, fresh, stepped = [], [], []
        for i, (b, confidence) in enumerate(detections):
            cx, position = points[i]
            if i in assigned:
                t = self.tracks[assigned[i]]
                earlier = (t.position, t.seen, t.cx)
                first_step = t.speed is None
                self._advance(t, b, cx, edges[i], now, height)
                if first_step and t.moves == 1 and not t.loose:
                    stepped.append((t, earlier))
            else:
                t = FruitTrack(
                    self.next_id, lane(b), tuple(b), cx=cx, position=position, seen=now, born=position, born_cx=cx,
                    edges=edges[i], born_edges=edges[i], mark=edges[i], anchor=(cx, position), anchor_time=now,
                    group=self.next_id,
                )
                self.next_id += 1
                self.tracks[t.id] = t
                fresh.append(t)
            t.lanes = (t.lanes + [lane(b)])[-self.RECENT_LANES:]
            # Làn chiếm đa số trong vài lần thấy gần nhất; hòa thì lấy làn mới thấy nhất.
            t.lane = max(
                set(t.lanes),
                key=lambda n: (t.lanes.count(n), max(k for k, v in enumerate(t.lanes) if v == n)),
            )
            output.append((t, float(confidence)))
        for t, earlier in stepped:
            self._adopt(t, earlier, now, height)
        for t, confidence in output:
            if t.group == t.id and t.hits <= self.NEWCOMER and t.id in self.tracks:
                self._join(t, now, height, sign, t in fresh)
            elif t.group != t.id and t.behind:
                # Vết bám sau một hạt, được thấy rõ ở nhiều khung hình cùng lúc với hạt đó mà hai khung không chồng
                # lên nhau, là một hạt thật đi sát đuôi: tách khỏi nhóm, tự có lệnh của nó.
                other = self.tracks.get(t.parent)
                if (
                    other is not None
                    and not other.missed
                    and confidence >= self.weak_conf
                    and not shared(t.bbox, other.bbox, self.SAME_SPOT)
                ):
                    t.apart += 1
                if t.apart >= self.PROVEN and t.moves >= 2:
                    t.group, t.behind = t.id, False
                    t.processed = t.issued
        self._absorb([t for t in self.tracks.values() if t.processed], now, sign)

        # 3. Nhóm nào phải phát lệnh bây giờ; vết nào hết hạn (hết hạn không bao giờ phát lệnh).
        def ready(t):
            # Sinh ra trước vạch và đã thật sự đi xuôi làn: khung ước lượng tiến rõ ràng ít nhất hai lần và đi
            # được một quãng tối thiểu. Khung chỉ co một mép, hay nhảy một lần từ chỗ này sang chỗ khác, thì không.
            travel = min(t.edges[0] - t.born_edges[0], t.edges[1] - t.born_edges[1]) / height
            return not t.parked and t.born < gate and t.moves >= 2 and travel >= self.min_travel

        groups = {}
        for t in self.tracks.values():
            groups.setdefault(t.group, []).append(t)
        due = []
        for members in groups.values():
            if any(t.processed for t in members):
                for t in members:
                    t.processed = True  # nhóm đã có lệnh: mọi vết của nó đều xong
                continue
            recent = [t for t in members if now - t.seen <= self.gap_seconds or not t.missed]
            source = None
            # Một vết của nhóm được thấy ở sau vạch, và nhóm có vết đã đi xuôi làn từ trước vạch: chính vết đó, một
            # vết vừa mất khung (hạt của nó chính là khung đang thấy ở sau vạch), hoặc một vết đang được thấy mà
            # mép trước đã chạm vạch. Hạt còn đang được thấy rõ ở phía trên vạch thì chờ nó tới: khung sai nằm
            # trước mặt hạt không làm lệnh phát sớm.
            below = [t for t in members if not t.missed and not t.parked and t.position >= gate]
            own = self.tracks.get(members[0].group)  # vết gốc của nhóm: vết của chính hạt
            coming = own is not None and not own.missed and not own.parked and own.edges[1] < gate
            if below and not coming and any(
                ready(t) and (t in below or t.missed or t.edges[1] >= gate) for t in recent
            ):
                source = [t for t in recent if not t.parked]
            else:
                for t in members:
                    if self._coasted(t, members, now, gate, lane, trigger_y, sign, ready):
                        t.predicted = True
                        source = [t]
                        break
            if source:
                # Lệnh mang phiếu của vết thấy hạt nhiều nhất trong nhóm.
                carrier = max(source, key=lambda t: (t.observations + (not t.missed), ready(t), -t.id))
                carrier.predicted = any(t.predicted for t in source)
                carrier.order = max(t.position + (t.speed or 0.0) * (now - t.seen) for t in source)
                # Khung ghi trong lệnh: khung của chính vết mang lệnh (chỗ dự đoán nếu nó vừa khuất); vết đó khuất đã
                # lâu thì lấy khung của vết trong nhóm đang được thấy ở xa nhất phía trước.
                front = max(source, key=lambda t: (not t.missed, t.position))
                carrier.place = self._place(carrier, now, sign) or front.bbox
                for t in members:
                    t.processed = t is not carrier
                carrier.issued = True
                due.append(carrier)
        # Hai nhóm cùng tới hạn ở một khung hình mà khung chồng lên nhau là một hạt: chỉ giữ lệnh của nhóm đi trước.
        due.sort(key=lambda t: -t.order)
        for carrier in list(due):
            if carrier in due:
                for t in self._absorb([carrier], now, sign):
                    if t in due:
                        due.remove(t)
        for t in list(self.tracks.values()):
            # Hạt đã phát lệnh mà khuất lúc đang lăn ngược lên được nhớ chỗ lâu như vết đứng yên: nó còn nằm đó.
            keep = self.park_keep_seconds if t.parked or (t.processed and t.retreat) else self.gap_seconds
            if t.missed and now - t.seen > keep and t not in due:
                del self.tracks[t.id]
        for t in due:
            t.crossed = True
        return output, due

    def _coasted(self, t, members, now, gate, lane, trigger_y, sign, ready):
        """Hạt của vết t khuất ngay trước vạch và theo tốc độ của nó thì đã qua vạch."""
        if (
            self.coast_seconds <= 0
            or not t.missed
            or t.missed > self.COAST_FRAMES
            or t.position >= gate
            or not ready(t)
            or min(t.speed, t.last_speed) <= 0
        ):
            return False
        # Tốc độ lấy mức thấp hơn giữa trung bình và bước gần nhất, nên hạt đang chậm lại hay dừng ngay trước vạch
        # không bị coi là đã qua.
        eta = (gate - t.position) / min(t.speed, t.last_speed)
        if eta > self.coast_seconds or now - t.seen < eta:
            return False
        shift = sign * t.speed * (now - t.seen)
        x1, y1, x2, y2 = t.bbox
        here = (x1, y1 + shift, x2, y2 + shift)
        if any(not m.missed and m is not t and shared(m.bbox, here, 0) for m in members):
            return False  # một vết khác của nhóm đang thấy hạt ở chỗ đó: hạt chưa khuất, chờ nó qua vạch
        # Hạt đang bay chéo sang làn khác hoặc ra ngoài thì không dự đoán: tới vạch nó phải còn ở làn mình.
        x, half = t.cx + t.drift * eta, (t.bbox[3] - t.bbox[1]) / 2
        return lane((x, trigger_y - half, x, trigger_y + half)) == t.lane
