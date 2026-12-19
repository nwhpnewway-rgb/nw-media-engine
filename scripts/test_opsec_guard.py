#!/usr/bin/env python3
"""Comprehensive unit & integration tests for fail-closed OPSEC lint guard.

Policy (Anh Hoang clarification, 2026-12-19 09:03, Item #254 / NWL #253):
- Public ocean carriers & their public domains in TPL_03 market news / TPL_04 technical
  guides MUST PASS without false positives.
- All New Way Logistics (NWL) shipment & internal operational leaks MUST FAIL CLOSED.

Runs cleanly under both `pytest` and `python3 -m unittest`.
"""
from __future__ import annotations

import base64
import copy
import gzip
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import instabox_render_reel  # noqa: E402
import opsec_guard  # noqa: E402
import reel_spec  # noqa: E402
import vm_render_reel  # noqa: E402
import vn_tts_guard  # noqa: E402


def _make_clean_tpl04_spec(source_note: str = opsec_guard.NEUTRAL_SOURCE_NOTE_VI) -> dict:
    p1 = (
        "Container lạnh tiêu chuẩn quốc tế giúp duy trì chuỗi cung ứng lạnh ổn định cho nông sản, thủy sản "
        "và hàng hóa nhạy cảm nhiệt độ xuyên suốt hành trình vận tải đa phương thức từ kho bãi tới cảng biển."
    )
    p2 = (
        "Kích thước vỏ tuân thủ nghiêm ngặt tiêu chuẩn I Sô sáu trăm sáu mươi tám và tiêu chuẩn nhiệt lạnh "
        "I Sô một ngàn bốn trăm chín mươi sáu gạch hai, đảm bảo luồng khí lạnh tuần hoàn đều."
    )
    p3 = (
        "Trước khi đóng hàng lên tàu container lạnh, kỹ thuật viên luôn kiểm tra gioăng cửa, lỗ thoát nước "
        "và nhiệt độ tiền làm lạnh đúng ngưỡng khuyến nghị của từng mặt hàng."
    )
    p4 = (
        "Liên hệ ngay đội ngũ kỹ thuật New Way Logistics để được tư vấn phương án vận chuyển đa phương thức "
        "an toàn, chuẩn kỹ thuật và tối ưu chi phí cho mọi lô hàng xuất nhập khẩu."
    )
    return {
        "schema": "nw-reel-v2",
        "reel_id": "TEST_TPL04_OPSEC_CLEAN",
        "template_id": "TPL_04_LOGISTICS_KNOWLEDGE_2D",
        "title": "Chuẩn kỹ thuật Container Lạnh ISO 668 & ISO 1496-2",
        "bgm_mood": "news_cnn",
        "source_note": source_note,
        "sources": [
            {"name": "ISO 668 Series 1 Freight Containers", "url": "https://example.com/iso-668"},
            {"name": "ISO 1496-2 Thermal Containers", "url": "https://example.com/iso-1496-2"},
            {"name": "CTU Code (IMO/ILO/UNECE)", "url": "https://example.com/ctu-code"},
        ],
        "slides": [
            {
                "type": "hero",
                "bg": "container_terminal",
                "kicker": "Kiến thức 2D · ISO 668",
                "headline": "Container Lạnh",
                "highlight": "chuẩn ISO 1496-2",
                "chips": [{"name": "40'RF", "trend": "flat"}],
                "parts": [{"display": "Chuẩn vận hành tàu container lạnh và chuỗi bảo quản.", "tts": p1}],
            },
            {
                "type": "bullets",
                "bg": "port_aerial",
                "kicker": "Thông số kỹ thuật",
                "headline": "Tiêu chuẩn quốc tế",
                "highlight": "ISO 668 · ISO 1496-2",
                "bullets": [
                    {"icon": "▸", "text": "Kích thước khung vỏ theo ISO 668", "note": "Tương thích mọi tàu container"},
                    {"icon": "▸", "text": "Kiểm soát nhiệt lạnh theo ISO 1496-2", "note": "Sổ tay Container Lạnh"},
                ],
                "parts": [{"display": "Tuân thủ ISO 668 và ISO 1496-2 trên mọi chuyến tàu biển.", "tts": p2}],
            },
            {
                "type": "bullets",
                "bg": "trucks_highway",
                "kicker": "Kiểm tra trước đóng hàng",
                "headline": "Ba bước kiểm vỏ",
                "highlight": "trước khi xếp hàng",
                "bullets": [{"icon": "▸", "text": "Gioăng cửa, sàn chữ T và tiền làm lạnh", "note": "CTU Code"}],
                "parts": [{"display": "Kiểm tra kỹ trước khi đưa lên tàu container lạnh.", "tts": p3}],
            },
            {
                "type": "cta",
                "bg": "port_cranes_sunset",
                "tagline": "NEWWAY Logistics — Vận tải đa phương thức",
                "parts": [{"display": "Theo dõi New Way Logistics để nhận thêm kiến thức.", "tts": p4}],
            },
        ],
    }


def _make_public_carrier_market_news_spec() -> dict:
    spec = _make_clean_tpl04_spec(
        source_note="Nguồn: Maersk, MSC, CMA CGM, COSCO, Hapag-Lloyd, ONE · Giá cước tham khảo"
    )
    spec["reel_id"] = "TEST_TPL03_PUBLIC_CARRIERS"
    spec["template_id"] = "TPL_03_MARKET_NEWS"
    spec["title"] = "Cập nhật giá cước tham khảo từ Maersk, MSC và CMA CGM"
    spec["sources"] = [
        {"name": "Maersk Market Update", "url": "https://www.maersk.com/news/articles/market-update"},
        {"name": "MSC Shipping Advisory", "url": "https://www.msc.com/en/newsroom"},
        {"name": "Hapag-Lloyd Market Insights", "url": "https://www.hapag-lloyd.com/en/news.html"},
    ]
    spec["slides"][0]["headline"] = "Hãng tàu MSC & Maersk"
    spec["slides"][0]["highlight"] = "điều chỉnh giá cước tham khảo"
    spec["slides"][1]["bullets"] = [
        {"icon": "▸", "text": "Maersk và Hapag-Lloyd công bố lịch tàu container 40'HC", "note": "maersk.com"},
        {"icon": "▸", "text": "COSCO, CMA CGM và ONE mở rộng đội tàu container lạnh 20ft", "note": "one-line.com"},
    ]
    for sl in spec["slides"]:
        sl["bg_video"] = "https://cdn.example.com/stock/port_motion.mp4"
    return spec


class TestOpsecGuardPositivePass(unittest.TestCase):
    def test_public_ocean_carriers_and_domains_pass_in_tpl03_and_tpl04(self) -> None:
        carrier_samples = [
            ("footer", "Source: Maersk Reefer Handbook"),
            ("source_note", "https://www.maersk.com/transportation-services/ocean-transport"),
            ("footer", "Nguồn: MSC Mediterranean Shipping Company"),
            ("source_note", "https://www.msc.com/en/solutions/reefer"),
            ("caption", "MSC shipping schedule · Hãng tàu MSC công bố giá cước tham khảo"),
            ("credits", "CMA CGM 40'HC Reefer · Hãng tàu: CMA CGM"),
            ("source", "https://www.cma-cgm.com/products-services/reefer"),
            ("footer", "COSCO Shipping Lines · Đội tàu COSCO tăng tuyến Á - Âu"),
            ("source_note", "https://lines.coscoshipping.com/home"),
            ("footer", "Source: Hapag-Lloyd Container Specification"),
            ("source_note", "https://www.hapag-lloyd.com/en/services-information/cargo-fleet/container.html"),
            ("footer", "Ocean Network Express · Hãng tàu ONE"),
            ("source_note", "https://www.one-line.com/en/standard-page/container-specifications"),
            ("source_note", "Evergreen Marine · HMM · Yang Ming · ZIM · Wan Hai · PIL · OOCL"),
            ("slides", [{"text": "Hãng tàu Maersk, MSC, CMA CGM, COSCO, Hapag-Lloyd, ONE cập nhật phụ phí"}]),
        ]
        for field, value in carrier_samples:
            with self.subTest(field=field, value=value):
                res = opsec_guard.audit_spec({field: value})
                self.assertTrue(res["pass"], f"Public ocean carrier should PASS for {field}={value!r}: {res}")
                self.assertEqual(res["error_count"], 0)

    def test_neutral_vi_and_en_footers_pass(self) -> None:
        spec = {
            "title": "Reefer Container Specifications (ISO 668 / ISO 1496-2)",
            "source_note": opsec_guard.NEUTRAL_SOURCE_NOTE_VI,
            "footer": opsec_guard.NEUTRAL_SOURCE_NOTE_EN,
            "credits": opsec_guard.NEUTRAL_SOURCE_NOTE_CTU_VI,
            "source": opsec_guard.NEUTRAL_SOURCE_NOTE_CTU_EN,
            "caption": "CTU Code (IMO/ILO/UNECE) · IMO 2020 low-sulfur standard",
            "slides": [
                {
                    "headline": "40'HC and 20ft container standards under ISO 668 & ISO 1496-2",
                    "subtitle": "Giá cước tham khảo & chi phí logistics cho khách hàng xuất nhập khẩu",
                    "text": "Fits on one line within max width; one container at a time.",
                    "parts": [
                        {
                            "display": "Tàu container, tàu biển, tàu chở hàng, chuyến tàu, tàu container lạnh đều tuân chuẩn ISO 668.",
                            "tts": "Tàu container, tàu biển, tàu chở hàng, chuyến tàu và tàu container lạnh.",
                        }
                    ],
                }
            ],
        }
        res = opsec_guard.audit_spec(spec)
        self.assertTrue(res["pass"], f"Unexpected OPSEC violations: {res}")
        self.assertEqual(res["error_count"], 0)

    def test_generic_vietnamese_and_english_terms_do_not_false_positive(self) -> None:
        safe_phrases = [
            "Nguồn: ISO 668 · ISO 1496-2 · Sổ tay Container Lạnh",
            "Source: ISO 668 · ISO 1496-2 · Refrigerated Container Handbook",
            "CTU Code (IMO/ILO/UNECE)",
            "40'HC",
            "20ft",
            "ISO 668",
            "ISO 1496-2",
            "tàu container",
            "tàu biển",
            "tàu chở hàng",
            "chuyến tàu",
            "tàu container lạnh",
            "tàu DAP và tàu NPK cập cảng",
            "Lịch Tàu DAP/MAP tuần này",
            "hãng tàu và cảng biển",
            "hãng tàu MSC và hãng tàu COSCO",
            "Hãng tàu: Maersk",
            "giá cước tham khảo",
            "chi phí logistics",
            "khách hàng xuất nhập khẩu",
            "tối ưu chi phí cho mọi lô hàng xuất nhập khẩu",
            "hợp đồng dài hạn với hãng tàu",
            "đặt booking sớm trước 2 tuần",
            "booking 40ft container lạnh",
            "chứng từ B/L gốc và phân biệt HBL và MBL",
            "quy định vận đơn đường biển 2026",
            "New Way Logistics — @newwaylogisticsjsc",
            "container vessel capacity 14,000 TEU",
            "IMO 2020 regulations",
            "24.845 tỷ, 12.000-18.000 TEU, 2026-12-19",
        ]
        for phrase in safe_phrases:
            with self.subTest(phrase=phrase):
                findings = opsec_guard.audit_text(phrase, field_path="test")
                self.assertEqual(findings, [], f"False positive on {phrase!r}: {findings}")

    def test_clean_tpl04_and_public_carrier_tpl03_pass_all_validators(self) -> None:
        specs = [
            _make_clean_tpl04_spec(source_note=opsec_guard.NEUTRAL_SOURCE_NOTE_VI),
            _make_clean_tpl04_spec(source_note=opsec_guard.NEUTRAL_SOURCE_NOTE_EN),
            _make_public_carrier_market_news_spec(),
        ]
        for spec in specs:
            with self.subTest(reel_id=spec["reel_id"], source_note=spec["source_note"]):
                self.assertTrue(opsec_guard.audit_spec(spec)["pass"])
                self.assertTrue(vn_tts_guard.audit_spec(spec, require_geo=False)["pass"])
                san, _ = reel_spec.sanitize(spec)
                self.assertEqual(san["source_note"], spec["source_note"])
                san_ib, _ = instabox_render_reel.validate_preflight_spec(spec, spec["reel_id"], "pillow")
                self.assertEqual(san_ib["source_note"], spec["source_note"])


class TestOpsecGuardNegativeFailClosed(unittest.TestCase):
    def test_rejects_vessel_names_in_display_fields(self) -> None:
        vessel_cases = [
            {"footer": "MV Star arriving Hai Phong"},
            {"source_note": "Data from M/V Pacific Horizon"},
            {"slide": {"text": "M.V. Ocean Pride discharge report"}},
            {"slides": [{"text": "S/S Atlantic Trader"}]},
            {"slides": [{"headline": "Vessel: Golden Lotus 09"}]},
            {"slides": [{"caption": "Tàu: Hải Đăng 09 cập cầu"}]},
            {"slides": [{"subtitle": "Tên tàu: Starlight"}]},
            {"slides": [{"parts": [{"display": "Lô hàng tàu ALPHA đã xong", "tts": "Lô hàng tàu ALPHA đã xong"}]}]},
        ]
        for payload in vessel_cases:
            with self.subTest(payload=payload):
                res = opsec_guard.audit_spec(payload)
                self.assertFalse(res["pass"], f"Expected vessel rejection for {payload!r}")
                self.assertTrue(
                    any(f["category"] == "vessel_name" for f in res["findings"]),
                    f"Expected vessel_name finding for {payload!r}: {res}",
                )

    def test_rejects_imo_and_mmsi_identifiers_in_all_target_fields(self) -> None:
        id_cases = [
            ("footer", "IMO 9876543"),
            ("source_note", "IMO:9876543"),
            ("source_note", "IMO-9876543"),
            ("source_note", "IMO9876543"),
            ("footer", "MMSI 123456789"),
            ("source_note", "MMSI:123456789"),
            ("source_note", "MMSI-123456789"),
            ("source_note", "MMSI123456789"),
        ]
        for field, val in id_cases:
            with self.subTest(field=field, val=val):
                for spec in (
                    {field: val},
                    {"slide": {"text": f"Ref {val}"}},
                    {"slides": [{"text": f"Ref {val}"}]},
                ):
                    res = opsec_guard.audit_spec(spec)
                    self.assertFalse(res["pass"], f"Expected IMO/MMSI rejection for {spec!r}")
                    self.assertTrue(
                        any(f["category"] == "vessel_id" for f in res["findings"]),
                        f"Expected vessel_id finding for {spec!r}: {res}",
                    )

    def test_rejects_shipment_identifiers_bl_booking_and_iso6346(self) -> None:
        shipment_cases = [
            ("footer", "B/L: MAEU123456789"),
            ("source_note", "B/L No: NWL-2026-001"),
            ("caption", "BL No. 98765432"),
            ("subtitle", "HBL: NWL2612001"),
            ("headline", "HBL 2612001"),
            ("credits", "MBL: HLCU99887766"),
            ("text", "Vận đơn số 12345678"),
            ("text", "Số vận đơn: NWL-001234"),
            ("footer", "Booking No: 234567890"),
            ("source_note", "Booking No. MAEU887766"),
            ("caption", "BKG#1234567"),
            ("caption", "BKG# 9876543"),
            ("text", "Số booking: 23456789"),
            ("text", "Số booking 99887766"),
            ("footer", "MSCU1234567"),
            ("source_note", "Container MSCU 123456-7 đã thông quan"),
            ("slides", [{"text": "Container MAEU 987654 3"}]),
            ("slides", [{"display": "Reefer HLXU1234567 · TCLZ7654321 · CAAJ0011223"}]),
        ]
        for field, val in shipment_cases:
            with self.subTest(field=field, val=val):
                res = opsec_guard.audit_spec({field: val})
                self.assertFalse(res["pass"], f"Expected shipment_id rejection for {field}={val!r}")
                self.assertTrue(
                    any(f["category"] == "shipment_id" for f in res["findings"]),
                    f"Expected shipment_id finding for {val!r}: {res}",
                )

    def test_rejects_internal_nwl_customer_contract_cost_and_invoice_leaks(self) -> None:
        internal_cases = [
            ("footer", "Hợp đồng số 12/2026/NWL"),
            ("source_note", "Hợp đồng số: HD-2026-09"),
            ("caption", "Contract No: NWL-2026-001"),
            ("credits", "Contract No. 998877"),
            ("slides", [{"text": "Khách hàng: Công ty TNHH Minh Phú"}]),
            ("slides", [{"subtitle": "Customer: Acme Seafood Corp"}]),
            ("slides", [{"text": "Consignee: ABC Global Trading"}]),
            ("slides", [{"text": "Giá vốn nội bộ tuyến Hải Phòng - Singapore"}]),
            ("slides", [{"text": "Chi phí nội bộ vận chuyển tuần này"}]),
            ("slides", [{"text": "Biên lợi nhuận nội bộ quý 4"}]),
            ("slides", [{"text": "Internal cost breakdown for Q4"}]),
            ("slides", [{"text": "Lô hàng NWL đang chờ hạ bãi"}]),
            ("slides", [{"text": "NWL Shipment #2026-088"}]),
            ("footer", "Invoice No: INV-2026-009"),
            ("source_note", "Hóa đơn số 0012345"),
            ("caption", "PO#45001234"),
            ("caption", "PO# 45001234"),
            ("text", "PO No: 2026-8812"),
        ]
        for field, val in internal_cases:
            with self.subTest(field=field, val=val):
                res = opsec_guard.audit_spec({field: val})
                self.assertFalse(res["pass"], f"Expected internal_ops rejection for {field}={val!r}")
                self.assertTrue(
                    any(f["category"] == "internal_ops" for f in res["findings"]),
                    f"Expected internal_ops finding for {val!r}: {res}",
                )

    def test_rejects_personal_pii_and_secrets(self) -> None:
        pii_cases = [
            ("footer", "Liên hệ ops.lead@client-company.vn"),
            ("source_note", "Email: john.doe@example-corp.com"),
            ("caption", "Gọi trực tiếp 0912 345 678"),
            ("text", "Zalo 0912.345.678 hoặc 0987654321"),
            ("footer", "+84 909 123 456"),
            ("slides", [{"text": "Phone: +1-555-234-5678"}]),
            ("slides", [{"text": "SĐT: 0388-112-233"}]),
        ]
        for field, val in pii_cases:
            with self.subTest(field=field, val=val):
                res = opsec_guard.audit_spec({field: val})
                self.assertFalse(res["pass"], f"Expected pii rejection for {field}={val!r}")
                self.assertTrue(
                    any(f["category"] == "pii" for f in res["findings"]),
                    f"Expected pii finding for {val!r}: {res}",
                )

        # Runtime-joined synthetic secrets (never constant-folded into .pyc; 0 gitleaks hits)
        secret_cases = [
            ("footer", "-".join(["xoxb", "123456789012", "123456789012", "SyntheticTokenValue"])),
            ("source_note", "_".join(["ghp", "A" * 36])),
            ("source_note", "_".join(["github", "pat", "11AAAAAAA0123456789", "syntheticTestToken"])),
            ("text", "".join(["AIza", "Sy", "0" * 33])),
            ("text", "-".join(["sk", "A" * 32])),
            ("text", "".join(["AKIA", "0" * 16])),
            ("slides", [{"text": " ".join(["-----BEGIN", "RSA", "PRIVATE", "KEY-----"])}]),
        ]
        for field, val in secret_cases:
            with self.subTest(field=field, kind="secret"):
                res = opsec_guard.audit_spec({field: val})
                self.assertFalse(res["pass"], f"Expected secret rejection for {field}")
                self.assertTrue(
                    any(f["category"] == "secret" for f in res["findings"]),
                    f"Expected secret finding for {field}: {res}",
                )

    def test_rejects_leak_inside_embedded_tpl_gz_b64(self) -> None:
        html = (
            "<html><body><footer>B/L No: NWL-2026-009 · Container MSCU1234567</footer>"
            '<script>window.__RICH_SPEC = {"source_note": "M/V Pacific Glory · IMO 9876543"};</script>'
            "</body></html>"
        )
        encoded = base64.b64encode(gzip.compress(html.encode("utf-8"))).decode("ascii")
        res = opsec_guard.audit_spec({"_tpl_gz_b64": encoded})
        self.assertFalse(res["pass"])
        self.assertGreaterEqual(res["error_count"], 4)

    def test_wired_into_reel_spec_vn_tts_guard_instabox_vm_render_and_qa(self) -> None:
        base = _make_clean_tpl04_spec()

        # 1) NWL shipment leak in extra top-level `footer` MUST be rejected by reel_spec BEFORE whitelisting strips it
        leak_footer = copy.deepcopy(base)
        leak_footer["footer"] = "B/L No: NWL-2026-001 · MSCU1234567"
        with self.assertRaises(reel_spec.Reject) as ctx:
            reel_spec.sanitize(leak_footer)
        self.assertIn("OPSEC", str(ctx.exception))

        # 2) Leak in `source_note` rejected by vn_tts_guard & instabox preflight
        leak_note = copy.deepcopy(base)
        leak_note["source_note"] = "Khách hàng: Công ty ABC · IMO 9876543"
        tts_res = vn_tts_guard.audit_spec(leak_note, require_geo=False)
        self.assertFalse(tts_res["pass"])
        self.assertTrue(any("OPSEC" in e for e in tts_res["errors"]))

        with self.assertRaises(opsec_guard.OPSECError):
            instabox_render_reel.validate_preflight_spec(leak_note, "TASK_LEAK", "pillow")

        # 3) Leak in `slides[].text` rejected by vm_render_reel EVEN WHEN skip_tts_guard=True
        leak_slide = copy.deepcopy(base)
        leak_slide["slides"][1]["text"] = "MV Star MMSI 123456789 · Booking No: 234567890"
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            dummy_timings = {"total_s": 4.0, "slides": [{"start_s": i, "end_s": i + 1, "parts": []} for i in range(4)]}
            with self.assertRaises(opsec_guard.OPSECError):
                vm_render_reel.render_reel_vm(
                    leak_slide,
                    dummy_timings,
                    td_p / "dummy.wav",
                    td_p / "out",
                    tmp_dir=td_p / "tmp",
                    skip_tts_guard=True,
                )

            # 4) qa.py spec subcommand fails closed on leak and passes on public-carrier spec
            carrier_spec = _make_public_carrier_market_news_spec()
            bad_spec_p = td_p / "bad.json"
            good_spec_p = td_p / "good.json"
            bad_qa_p = td_p / "bad_qa.json"
            good_qa_p = td_p / "good_qa.json"
            bad_spec_p.write_text(json.dumps(leak_slide, ensure_ascii=False), encoding="utf-8")
            good_spec_p.write_text(json.dumps(carrier_spec, ensure_ascii=False), encoding="utf-8")

            p_bad = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "qa.py"), "spec", str(bad_spec_p), "--out", str(bad_qa_p)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(p_bad.returncode, 1, p_bad.stdout + p_bad.stderr)
            bad_qa = json.loads(bad_qa_p.read_text(encoding="utf-8"))
            self.assertFalse(bad_qa["pass"])
            self.assertGreater(bad_qa["opsec"]["error_count"], 0)

            p_good = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "qa.py"), "spec", str(good_spec_p), "--out", str(good_qa_p)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(p_good.returncode, 0, p_good.stdout + p_good.stderr)
            good_qa = json.loads(good_qa_p.read_text(encoding="utf-8"))
            self.assertTrue(good_qa["pass"])
            self.assertEqual(good_qa["opsec"]["error_count"], 0)


class TestRepoWideOpsecRegression(unittest.TestCase):
    def test_zero_nwl_shipment_or_vessel_leaks_across_repo_templates_and_examples(self) -> None:
        res = opsec_guard.scan_repo(REPO_ROOT)
        self.assertGreater(res["files_scanned"], 20)
        self.assertTrue(res["pass"], f"Repo-wide OPSEC scan failed: {res['errors']}")
        self.assertEqual(res["error_count"], 0)

    def test_ci_workflow_enforces_opsec_guard(self) -> None:
        ci_text = (REPO_ROOT / ".github" / "workflows" / "ci-lint-opsec.yml").read_text(encoding="utf-8")
        self.assertIn("scripts/opsec_guard.py --self-test", ci_text)
        self.assertIn("scripts/opsec_guard.py --scan-repo .", ci_text)
        self.assertIn("test_opsec_guard.py", ci_text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
