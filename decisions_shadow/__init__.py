"""Nhánh shadow OpenAI Decisions: mỗi hạt có lệnh ITEM được gửi đúng một crop rõ nhất, kết quả chỉ được ghi lại.

Nhánh này KHÔNG điều khiển máy: route của ITEM luôn là của classifier local. Mặc định không có mạng, không đọc API key;
client "fake" trả lời ngay trong máy. Kế hoạch: D:/Project/Ke_hoach_Decisions_API_shadow.md.
"""

SCHEMA_VERSION = 1
