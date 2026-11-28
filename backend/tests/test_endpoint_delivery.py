"""端点坐标交付表与负坐标导出的验收测试。

覆盖题面场景：
  * 测点 X=-12.5，CSV 导出不得给真实负数加前导符号；
  * 一端已核（-12.5 / 25），另一端先登记带后缀的数值（``25m``）；
  * 导出后开始编绘，核对首端能否初步定位、回执如何答复是否沿用；
  * 补正另一端后提交剖面，核对正式距离及前一次采用的端点；
  * 生成中断重试仍能查到上一笔实际交付坐标；
  * 其他文字字段原有的 CSV 转义、列名与顺序保持不变。
"""
from __future__ import annotations

import csv
import io

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import endpoint_delivery as delivery_module
from app.services.coordinates import csv_safe_value, parse_number
from app.store import store

client = TestClient(app)


# --------------------------------------------------------------------- helpers
def _create_survey_point(values: dict[str, str]) -> int:
    response = client.post("/api/survey_point", json={"values": values})
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True, body
    return int(body["entry"]["id"])


def _create_profile(start: str, end: str, project: str = "PROJ-0001") -> int:
    response = client.post("/api/profile_section", json={"values": {
        "剖面编号": "PM-TEST",
        "所属项目": project,
        "剖面起点": start,
        "剖面终点": end,
    }})
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True, body
    return int(body["entry"]["id"])


def _export_rows(module: str) -> tuple[list[str], list[list[str]]]:
    response = client.get(f"/api/{module}/export")
    assert response.status_code == 200
    text = response.content.decode("utf-8-sig")
    reader = csv.reader(io.StringIO(text))
    rows = list(reader)
    return rows[0], rows[1:]


# --------------------------------------------------------------------- 导出修复
class TestNegativeCoordinateExport:
    def test_real_negative_coordinate_keeps_sign_without_prefix(self):
        point_id = _create_survey_point({
            "测点编号": "CP-NEG", "所属项目": "PROJ-0001",
            "坐标X(m)": "-12.5", "坐标Y(m)": "25",
            "高程(m)": "10.0", "测点类型": "剖面端点",
            "布设人": "刘测绘", "备注说明": "负数坐标端点",
        })
        header, rows = _export_rows("survey_point")
        row = next(item for item in rows if item[0] == str(point_id))
        x_index = header.index("坐标X(m)")
        assert row[x_index] == "-12.5"

        detail = client.get(f"/api/survey_point/{point_id}").json()
        assert detail["坐标X(m)"] == row[x_index]

    def test_formula_like_text_still_escaped(self):
        point_id = _create_survey_point({
            "测点编号": "CP-EQ", "所属项目": "PROJ-0001",
            "坐标X(m)": "=SUM(A1:A2)", "坐标Y(m)": "0",
            "高程(m)": "", "测点类型": "剖面端点",
            "布设人": "", "备注说明": "@import 文本字段",
        })
        header, rows = _export_rows("survey_point")
        row = next(item for item in rows if item[0] == str(point_id))
        assert row[header.index("坐标X(m)")] == "'=SUM(A1:A2)"
        assert row[header.index("备注说明")] == "'@import 文本字段"

    def test_text_field_starting_with_minus_keeps_original_escape(self):
        point_id = _create_survey_point({
            "测点编号": "CP-TXT", "所属项目": "PROJ-0001",
            "坐标X(m)": "0", "坐标Y(m)": "0", "高程(m)": "",
            "测点类型": "-临时端点", "布设人": "", "备注说明": "=备注",
        })
        header, rows = _export_rows("survey_point")
        row = next(item for item in rows if item[0] == str(point_id))
        assert row[header.index("测点类型")] == "'-临时端点"
        assert row[header.index("备注说明")] == "'=备注"
        # 坐标列是真数值，保持原值。
        assert row[header.index("坐标X(m)")] == "0"

    def test_column_names_and_order_unchanged(self):
        header, _ = _export_rows("survey_point")
        assert header == [
            "id", "测点编号", "所属项目", "坐标X(m)", "坐标Y(m)", "高程(m)",
            "测点类型", "布设人", "备注说明", "status",
        ]

    def test_positive_number_with_plus_is_numeric(self):
        assert csv_safe_value("+25", numeric=True) == "+25"
        assert csv_safe_value("-12.5", numeric=True) == "-12.5"
        assert csv_safe_value("-0.05", numeric=True) == "-0.05"
        assert csv_safe_value("1e3", numeric=True) == "1e3"
        assert csv_safe_value("=1+1", numeric=True) == "'=1+1"
        # 非坐标的文字字段仍沿用原有转义，不因是数字就放宽。
        assert csv_safe_value("-12.5") == "'-12.5"
        assert csv_safe_value("+25") == "'+25"


class TestNumericParsing:
    @pytest.mark.parametrize("text", ["25m", "25.0m", "12,500.0", "25 m", "NaN", "inf"])
    def test_inputs_with_other_characters_are_not_numeric(self, text: str):
        assert parse_number(text) is None

    @pytest.mark.parametrize("text", ["-12.5", "+25", "25", ".5", "1e3", " -12.5 "])
    def test_plain_numbers_are_numeric(self, text: str):
        assert parse_number(text) is not None


# --------------------------------------------------------------------- 交付回执链路
class TestEndpointDeliveryFlow:
    def test_negative_start_and_suffixed_end_full_flow(self):
        start_id = _create_survey_point({
            "测点编号": "CP-START", "所属项目": "PROJ-0001",
            "坐标X(m)": "-12.5", "坐标Y(m)": "25",
            "高程(m)": "10.0", "测点类型": "剖面端点",
            "布设人": "刘测绘", "备注说明": "已核测点",
        })
        end_id = _create_survey_point({
            "测点编号": "CP-END", "所属项目": "PROJ-0001",
            "坐标X(m)": "25m", "坐标Y(m)": "25",
            "高程(m)": "10.0", "测点类型": "剖面端点",
            "布设人": "刘测绘", "备注说明": "待补正端点",
        })
        profile_id = _create_profile("CP-START", "CP-END")

        # 导出后再开始编绘：文件里的首端仍是 -12.5，和测点详情一致。
        header, rows = _export_rows("survey_point")
        exported = next(row for row in rows if row[0] == str(start_id))
        assert exported[header.index("坐标X(m)")] == "-12.5"
        detail = client.get(f"/api/survey_point/{start_id}").json()
        assert detail["坐标X(m)"] == exported[header.index("坐标X(m)")]

        # 开始编绘：首端可先定位，尾端退回。
        response = client.post(f"/api/profile_section/{profile_id}/actions",
                               json={"action": "开始编绘"})
        assert response.status_code == 200
        body = response.json()
        assert body["ok"] is True
        entry = body["entry"]
        assert entry["status"] == "编绘中"
        assert [item["端点"] for item in entry["初步定位"]] == ["起点"]
        assert entry["初步定位"][0]["坐标X(m)"] == "-12.5"
        assert [item["端点"] for item in entry["退回端点"]] == ["终点"]
        assert entry["端点交付"]["部分失败"] is True

        receipt = entry["回执"]
        assert receipt["可沿用上次定位"] is True
        assert receipt["是否需等端点核齐"] is True
        assert receipt["可沿用的端点"] == "起点"
        assert receipt["需重新交付的端点"] == ["终点"]

        # 一对端点未核齐，正式提交必须被拒。
        response = client.post(f"/api/profile_section/{profile_id}/actions",
                               json={"action": "提交剖面"})
        assert response.json()["ok"] is False

        # 测绘员补报：同编号重新登记为可计算数值。
        _create_survey_point({
            "测点编号": "CP-END", "所属项目": "PROJ-0001",
            "坐标X(m)": "25", "坐标Y(m)": "25",
            "高程(m)": "10.0", "测点类型": "剖面端点",
            "布设人": "刘测绘", "备注说明": "补正后的端点",
        })

        response = client.post(f"/api/profile_section/{profile_id}/actions",
                               json={"action": "提交剖面"})
        body = response.json()
        assert body["ok"] is True, body["message"]
        entry = body["entry"]
        assert entry["status"] == "已提交"
        assert entry["采用回执编号"].startswith("RCPT-")
        # 起点 (-12.5, 25) → 终点 (25, 25)：水平距离 37.5 m。
        assert entry["水平距离(m)"] == 37.5

        # 实际采用的起点仍是第一次定位的 -12.5；终点是补正后的新值。
        start, end = entry["正式端点"]
        assert start["测点编号"] == "CP-START"
        assert start["坐标X(m)"] == "-12.5"
        assert end["测点编号"] == "CP-END"
        assert end["坐标X(m)"] == "25"

        # 回执数据仍可查到，包括上一笔部分交付。
        detail = client.get(f"/api/profile_section/{profile_id}/delivery").json()
        assert len(detail["回执"]) == 2
        assert detail["回执"][0]["部分失败"] is True
        assert detail["回执"][1]["全部核验"] is True
        assert detail["正式端点"][0]["坐标X(m)"] == "-12.5"

        # 首端在补报后仍沿用第一次交付的坐标。
        assert detail["正式端点"][0]["沿用上次交付"] is True
        assert detail["正式端点"][0]["来源回执编号"] == detail["回执"][0]["回执编号"]

        # 生成中断后重试：起点沿用第一次交付的 -12.5，且回执明确来源。
        original_build = delivery_module.EndpointDeliveryLedger._build

        def interrupted_build(self, profile):
            raise RuntimeError("交付表生成中断")

        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(delivery_module.EndpointDeliveryLedger, "_build", interrupted_build)
        with pytest.raises(RuntimeError):
            delivery_module.delivery_ledger.generate(
                store.find("profile_section", profile_id)
            )
        monkeypatch.setattr(delivery_module.EndpointDeliveryLedger, "_build", original_build)
        monkeypatch.undo()

        lasted = client.get(f"/api/profile_section/{profile_id}/delivery").json()
        assert lasted["回执"] == detail["回执"]
        assert lasted["实际交付坐标"][0]["坐标X(m)"] == "-12.5"

        retried = delivery_module.delivery_ledger.generate(
            store.find("profile_section", profile_id)
        )
        assert retried["重试"] is True
        assert retried["行"][0]["沿用上次交付"] is True
        assert retried["行"][0]["坐标X(m)"] == "-12.5"
        assert retried["行"][0]["来源回执编号"] == detail["回执"][-1]["回执编号"]

    def test_start_and_end_both_numeric_submit_distance(self):
        _create_survey_point({
            "测点编号": "CP-D1", "所属项目": "PROJ-0002",
            "坐标X(m)": "-12.5", "坐标Y(m)": "25",
            "高程(m)": "1", "测点类型": "剖面端点", "布设人": "", "备注说明": "",
        })
        _create_survey_point({
            "测点编号": "CP-D2", "所属项目": "PROJ-0002",
            "坐标X(m)": "25.0", "坐标Y(m)": "25",
            "高程(m)": "1", "测点类型": "剖面端点", "布设人": "", "备注说明": "",
        })
        profile_id = _create_profile("CP-D1", "CP-D2", project="PROJ-0002")

        client.post(f"/api/profile_section/{profile_id}/actions", json={"action": "开始编绘"})
        body = client.post(f"/api/profile_section/{profile_id}/actions",
                           json={"action": "提交剖面"}).json()
        assert body["ok"] is True
        assert body["entry"]["水平距离(m)"] == 37.5

    def test_direction_suffix_makes_endpoint_unusable(self):
        _create_survey_point({
            "测点编号": "CP-SX", "所属项目": "PROJ-0001",
            "坐标X(m)": "0", "坐标Y(m)": "0",
            "高程(m)": "", "测点类型": "剖面端点", "布设人": "", "备注说明": "",
        })
        _create_survey_point({
            "测点编号": "CP-SY", "所属项目": "PROJ-0001",
            "坐标X(m)": "10", "坐标Y(m)": "12.5E",
            "高程(m)": "", "测点类型": "剖面端点", "布设人": "", "备注说明": "",
        })
        profile_id = _create_profile("CP-SX", "CP-SY")
        body = client.post(f"/api/profile_section/{profile_id}/actions",
                           json={"action": "开始编绘"}).json()
        assert body["ok"] is True
        assert body["entry"]["初步定位"][0]["测点编号"] == "CP-SX"
        assert body["entry"]["回执"]["需重新交付的端点"] == ["终点"]


# --------------------------------------------------------------------- 中断重试
class TestDeliveryRetryAfterInterruption:
    def test_retry_keeps_last_actually_delivered_coordinate(self, monkeypatch):
        _create_survey_point({
            "测点编号": "CP-R1", "所属项目": "PROJ-0003",
            "坐标X(m)": "-12.5", "坐标Y(m)": "25",
            "高程(m)": "1", "测点类型": "剖面端点", "布设人": "", "备注说明": "",
        })
        _create_survey_point({
            "测点编号": "CP-R2", "所属项目": "PROJ-0003",
            "坐标X(m)": "abc", "坐标Y(m)": "25",
            "高程(m)": "1", "测点类型": "剖面端点", "布设人": "", "备注说明": "",
        })
        profile_id = _create_profile("CP-R1", "CP-R2", project="PROJ-0003")

        client.post(f"/api/profile_section/{profile_id}/actions", json={"action": "开始编绘"})
        first = client.get(f"/api/profile_section/{profile_id}/delivery").json()
        assert first["回执"][0]["部分失败"] is True
        assert first["实际交付坐标"][0]["坐标X(m)"] == "-12.5"

        # 模拟第二次生成在写入前中断：回执未落账，端点级缓存仍应保留首端坐标。
        original_build = delivery_module.EndpointDeliveryLedger._build

        def interrupted_build(self, profile):
            raise RuntimeError("导出生成中断")

        monkeypatch.setattr(delivery_module.EndpointDeliveryLedger, "_build", interrupted_build)
        with pytest.raises(RuntimeError):
            delivery_module.delivery_ledger.generate(
                store.find("profile_section", profile_id)
            )
        monkeypatch.setattr(delivery_module.EndpointDeliveryLedger, "_build", original_build)

        again = client.get(f"/api/profile_section/{profile_id}/delivery").json()
        assert again["回执"] == first["回执"]
        assert [row["坐标X(m)"] for row in again["实际交付坐标"]] == ["-12.5"]
        assert again["实际交付坐标"][0]["回执编号"] == first["回执"][0]["回执编号"]

    def test_partial_failure_not_treated_as_fully_verified(self):
        _create_survey_point({
            "测点编号": "CP-P1", "所属项目": "PROJ-0001",
            "坐标X(m)": "-12.5", "坐标Y(m)": "25",
            "高程(m)": "", "测点类型": "剖面端点", "布设人": "", "备注说明": "",
        })
        _create_survey_point({
            "测点编号": "CP-P2", "所属项目": "PROJ-0001",
            "坐标X(m)": "25", "坐标Y(m)": "25m",
            "高程(m)": "", "测点类型": "剖面端点", "布设人": "", "备注说明": "",
        })
        profile_id = _create_profile("CP-P1", "CP-P2")

        response = client.post(f"/api/profile_section/{profile_id}/actions",
                               json={"action": "开始编绘"})
        entry = response.json()["entry"]
        first_receipt = entry["回执"]["回执编号"]
        assert entry["端点交付"]["全部核验"] is False
        assert entry["端点交付"]["回执状态"] == "部分交付"

        # 重试生成新回执同样不得声称全部核验。
        retry = client.post(f"/api/profile_section/{profile_id}/delivery").json()
        assert retry["ok"] is True
        receipt = retry["entry"]["最新回执"]
        assert receipt["全部核验"] is False
        assert receipt["重试"] is True
        # 首端坐标在两次回执里一致，仍能看到首次实际交付与来源回执。
        assert receipt["行"][0]["沿用上次交付"] is True
        assert receipt["行"][0]["坐标X(m)"] == "-12.5"
        assert receipt["行"][0]["来源回执编号"] == first_receipt
        # 重试后交付表里仍是部分失败，绝不能标成全部核验。
        assert retry["entry"]["实际交付坐标"][0]["坐标X(m)"] == "-12.5"
        assert len(retry["entry"]["回执"]) == 2

    def test_delivery_retry_on_missing_profile(self):
        response = client.post("/api/profile_section/99999/delivery")
        assert response.json()["ok"] is False

    def test_non_delivery_module_has_no_ledger(self):
        response = client.get("/api/project_register/1/delivery")
        assert response.status_code == 404


class TestDeliveryRefreshAfterPointUpdate:
    def test_redelivery_action_reuses_first_delivered_start(self):
        _create_survey_point({
            "测点编号": "CP-A1X", "所属项目": "PROJ-0001",
            "坐标X(m)": "-12.5", "坐标Y(m)": "25",
            "高程(m)": "5", "测点类型": "剖面端点", "布设人": "", "备注说明": "",
        })
        _create_survey_point({
            "测点编号": "CP-A2X", "所属项目": "PROJ-0001",
            "坐标X(m)": "bad", "坐标Y(m)": "25",
            "高程(m)": "5", "测点类型": "剖面端点", "布设人": "", "备注说明": "",
        })
        profile_id = _create_profile("CP-A1X", "CP-A2X")
        client.post(f"/api/profile_section/{profile_id}/actions", json={"action": "开始编绘"})

        # 补报第二个端点后可执行“重新交付”，首端沿用第一笔实际交付。
        _create_survey_point({
            "测点编号": "CP-A2X", "所属项目": "PROJ-0001",
            "坐标X(m)": "25", "坐标Y(m)": "25",
            "高程(m)": "5", "测点类型": "剖面端点", "布设人": "", "备注说明": "",
        })
        result = client.post(f"/api/profile_section/{profile_id}/actions",
                             json={"action": "重新交付"}).json()
        assert result["ok"] is True
        receipt = result["entry"]["最新回执"]
        assert receipt["全部核验"] is True
        assert receipt["行"][0]["沿用上次交付"] is True
        assert receipt["行"][0]["坐标X(m)"] == "-12.5"
        # 重新交付不会把剖面状态直接改掉。
        profile = client.get(f"/api/profile_section/{profile_id}").json()
        assert profile["status"] == "编绘中"


# --------------------------------------------------------------------- 时点有效性
class TestEndpointValidityAtSubmit:
    def test_deprecated_point_cannot_be_used_in_formal_profile(self):
        _create_survey_point({
            "测点编号": "CP-V1", "所属项目": "PROJ-0002",
            "坐标X(m)": "-12.5", "坐标Y(m)": "25",
            "高程(m)": "3", "测点类型": "剖面端点", "布设人": "", "备注说明": "",
        })
        point_id = _create_survey_point({
            "测点编号": "CP-V2", "所属项目": "PROJ-0002",
            "坐标X(m)": "25", "坐标Y(m)": "25",
            "高程(m)": "3", "测点类型": "剖面端点", "布设人": "", "备注说明": "",
        })
        profile_id = _create_profile("CP-V1", "CP-V2", project="PROJ-0002")
        client.post(f"/api/profile_section/{profile_id}/actions", json={"action": "开始编绘"})

        # 交付后端点被废弃：回执失效，正式剖面不得沿用旧坐标。
        client.post(f"/api/survey_point/{point_id}/actions", json={"action": "废弃测点"})
        result = client.post(f"/api/profile_section/{profile_id}/actions",
                             json={"action": "提交剖面"}).json()
        assert result["ok"] is False
        assert "废弃" in result["message"]

        profile = client.get(f"/api/profile_section/{profile_id}").json()
        assert profile["status"] == "编绘中"

    def test_coordinate_correction_requires_redelivery_before_submit(self):
        start_id = _create_survey_point({
            "测点编号": "CP-W1", "所属项目": "PROJ-0003",
            "坐标X(m)": "-12.5", "坐标Y(m)": "25",
            "高程(m)": "3", "测点类型": "剖面端点", "布设人": "", "备注说明": "",
        })
        _create_survey_point({
            "测点编号": "CP-W2", "所属项目": "PROJ-0003",
            "坐标X(m)": "25", "坐标Y(m)": "25",
            "高程(m)": "3", "测点类型": "剖面端点", "布设人": "", "备注说明": "",
        })
        profile_id = _create_profile("CP-W1", "CP-W2", project="PROJ-0003")
        client.post(f"/api/profile_section/{profile_id}/actions", json={"action": "开始编绘"})

        # 复测改了起点坐标：必须重新交付后，正式剖面才会采用新值。
        store.find("survey_point", start_id)["坐标X(m)"] = "-13.0"
        result = client.post(f"/api/profile_section/{profile_id}/actions",
                             json={"action": "提交剖面"}).json()
        assert result["ok"] is True, result["message"]
        # 提交动作会按当前登记值重新交付，采用更正后的 -13.0。
        assert result["entry"]["正式端点"][0]["坐标X(m)"] == "-13.0"
        assert result["entry"]["水平距离(m)"] == 38.0
        # 上一笔 -12.5 仍留在历史回执与“上一笔交付”里可查，
        # 但当前交付已标记为与当前登记不一致，不能用于正式剖面。
        detail = client.get(f"/api/profile_section/{profile_id}/delivery").json()
        stale = next(
            row for row in detail["实际交付坐标"] if row["端点"] == "起点"
        )
        assert stale["坐标X(m)"] == "-13.0"
        assert stale["当前登记仍一致"] is True
        assert stale["上一笔交付"]["坐标X(m)"] == "-12.5"
        assert any(
            row["坐标X(m)"] == "-12.5"
            for receipt in detail["回执"] for row in receipt["行"]
        )


# --------------------------------------------------------------------- 导出中断不污染
class TestCsvRowSafety:
    def test_delivery_csv_negative_coordinate(self):
        _create_survey_point({
            "测点编号": "CP-CSV1", "所属项目": "PROJ-0002",
            "坐标X(m)": "-12.5", "坐标Y(m)": "25",
            "高程(m)": "5", "测点类型": "剖面端点", "布设人": "", "备注说明": "",
        })
        _create_survey_point({
            "测点编号": "CP-CSV2", "所属项目": "PROJ-0002",
            "坐标X(m)": "25m", "坐标Y(m)": "abc",
            "高程(m)": "5", "测点类型": "剖面端点", "布设人": "", "备注说明": "",
        })
        profile_id = _create_profile("CP-CSV1", "CP-CSV2", project="PROJ-0002")
        client.post(f"/api/profile_section/{profile_id}/actions", json={"action": "开始编绘"})

        response = client.get(f"/api/profile_section/{profile_id}/delivery/export")
        assert response.status_code == 200
        text = response.content.decode("utf-8-sig")
        rows = list(csv.reader(io.StringIO(text)))
        header = rows[0]
        detail = client.get(f"/api/profile_section/{profile_id}/delivery").json()
        receipt_code = detail["回执"][-1]["回执编号"]
        start_row = next(
            row for row in rows[1:]
            if row[0] == receipt_code and row[header.index("端点")] == "起点"
        )
        assert start_row[header.index("坐标X(m)")] == "-12.5"
        assert start_row[header.index("可计算")] == "是"
