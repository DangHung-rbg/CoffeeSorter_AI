"""Viết file ONNX tí hon cho test, không cần gói onnx (Python của app chỉ có onnxruntime).

File .onnx là một thông điệp protobuf; ở đây chỉ viết đúng những trường mà hai model giả cần (số trường lấy từ
onnx.proto). Hai model:
  - classifier(): ảnh NCHW -> trung bình từng kênh -> một lớp tuyến tính -> logits [N, số đầu ra];
  - detector(): trả về đúng các khung đã cho, dạng YOLO một lớp [1, 5, N], với mọi ảnh.
"""

import json
import struct
from pathlib import Path

FLOAT = 1  # TensorProto.DataType.FLOAT
ATTRIBUTE_INT, ATTRIBUTE_INTS = 2, 7  # AttributeProto.AttributeType


def _varint(value):
    value &= (1 << 64) - 1  # số âm được viết như int64 bù hai
    out = bytearray()
    while True:
        low, value = value & 0x7F, value >> 7
        out.append(low | (0x80 if value else 0))
        if not value:
            return bytes(out)


def _number(field, value):
    return _varint(field << 3) + _varint(value)


def _blob(field, data):
    data = data.encode("utf-8") if isinstance(data, str) else bytes(data)
    return _varint(field << 3 | 2) + _varint(len(data)) + data


def _tensor(name, dims, values):
    """TensorProto float32: dims = 1, data_type = 2, name = 8, raw_data = 9."""
    values = [float(v) for v in values]
    count = 1
    for dim in dims:
        count *= dim
    if count != len(values):
        raise ValueError(f"{name}: {len(values)} giá trị không khớp cỡ {dims}")
    return (b"".join(_number(1, dim) for dim in dims) + _number(2, FLOAT) + _blob(8, name)
            + _blob(9, struct.pack(f"<{len(values)}f", *values)))


def _value_info(name, dims):
    """ValueInfoProto float32; mỗi chiều là một số (cố định) hoặc một tên (tự do)."""
    shape = b"".join(
        _blob(1, _blob(2, dim) if isinstance(dim, str) else _number(1, dim))  # Dimension: dim_value = 1, dim_param = 2
        for dim in dims
    )
    tensor_type = _number(1, FLOAT) + _blob(2, shape)  # TypeProto.Tensor: elem_type = 1, shape = 2
    return _blob(1, name) + _blob(2, _blob(1, tensor_type))  # ValueInfoProto: name = 1, type = 2 (tensor_type = 1)


def _node(op, inputs, outputs, **attributes):
    """NodeProto: input = 1, output = 2, name = 3, op_type = 4, attribute = 5."""
    body = b"".join(_blob(1, name) for name in inputs) + b"".join(_blob(2, name) for name in outputs)
    body += _blob(3, f"{op}_{outputs[0]}") + _blob(4, op)
    for name, value in attributes.items():
        if isinstance(value, int):  # AttributeProto: name = 1, i = 3, ints = 8, type = 20
            attribute = _blob(1, name) + _number(3, value) + _number(20, ATTRIBUTE_INT)
        else:
            attribute = _blob(1, name) + b"".join(_number(8, v) for v in value) + _number(20, ATTRIBUTE_INTS)
        body += _blob(5, attribute)
    return body


def _model(path, nodes, initializers, inputs, outputs, metadata):
    """ModelProto: ir_version = 1, producer_name = 2, graph = 7, opset_import = 8, metadata_props = 14.
    GraphProto: node = 1, name = 2, initializer = 5, input = 11, output = 12."""
    graph = b"".join(_blob(1, node) for node in nodes) + _blob(2, "tiny")
    graph += b"".join(_blob(5, tensor) for tensor in initializers)
    graph += b"".join(_blob(11, value) for value in inputs) + b"".join(_blob(12, value) for value in outputs)
    model = _number(1, 8) + _blob(2, "tests/tiny_onnx.py") + _blob(7, graph)
    model += _blob(8, _blob(1, "") + _number(2, 13))  # OperatorSetIdProto: domain = 1, version = 2
    for key, value in metadata.items():
        model += _blob(14, _blob(1, key) + _blob(2, value))  # StringStringEntryProto: key = 1, value = 2
    path = Path(path)
    path.write_bytes(model)
    return path


def classifier(path, weight, bias, size=8, batch="batch", class_names=None, metadata=None, declared_outputs=None):
    """Classifier giả: logits = (trung bình từng kênh R, G, B của ảnh đã chuẩn hóa) x weight + bias.

    weight: 3 hàng (kênh R, G, B), mỗi hàng một số cho từng đầu ra; bias: một số cho từng đầu ra.
    batch: tên (cỡ lô tự do) hoặc số (cỡ lô cố định). class_names: danh sách ghi vào metadata class_names dạng JSON,
    None thì không ghi. metadata: các khóa metadata khác, ghi nguyên văn. declared_outputs: chiều lớp ghi trong
    khai báo đầu ra của file (mặc định là số đầu ra thật; đưa một tên để file không nói số đầu ra).
    """
    outputs = len(bias)
    if len(weight) != 3 or any(len(row) != outputs for row in weight):
        raise ValueError("weight phải có 3 hàng, mỗi hàng một số cho từng đầu ra")
    props = dict(metadata or {})
    if class_names is not None:
        props["class_names"] = json.dumps(list(class_names))
    return _model(
        path,
        nodes=[
            _node("GlobalAveragePool", ["images"], ["pooled"]),
            _node("Flatten", ["pooled"], ["channels"], axis=1),
            _node("Gemm", ["channels", "weight", "bias"], ["logits"]),
        ],
        initializers=[
            _tensor("weight", [3, outputs], [v for row in weight for v in row]),
            _tensor("bias", [outputs], bias),
        ],
        inputs=[_value_info("images", [batch, 3, size, size])],
        outputs=[_value_info("logits", [batch, outputs if declared_outputs is None else declared_outputs])],
        metadata=props,
    )


def detector(path, boxes=((16.0, 16.0, 8.0, 8.0, 0.9),), size=32):
    """Detector giả kiểu YOLO một lớp: với mọi ảnh, trả về đúng các khung (cx, cy, w, h, độ tin) theo pixel của ảnh
    vuông `size` mà model nhận."""
    count = len(boxes)
    return _model(
        path,
        nodes=[
            _node("ReduceMean", ["images"], ["channels"], axes=[2, 3], keepdims=0),
            _node("MatMul", ["channels", "nothing"], ["zero"]),  # [1, N] toàn số 0: ảnh không đổi được kết quả
            _node("Add", ["boxes", "zero"], ["output0"]),
        ],
        initializers=[
            _tensor("nothing", [3, count], [0.0] * (3 * count)),
            _tensor("boxes", [1, 5, count], [box[row] for row in range(5) for box in boxes]),
        ],
        inputs=[_value_info("images", [1, 3, size, size])],
        outputs=[_value_info("output0", [1, 5, count])],
        metadata={},
    )
