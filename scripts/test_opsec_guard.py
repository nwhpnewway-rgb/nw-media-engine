#!/usr/bin/env python3
"""Comprehensive unit & integration tests for fail-closed OPSEC lint guard.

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


class TestOpsecGuardPositivePass(unittest.TestCase):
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
                    "headline": "One of the key standards for container safety",
                    "subtitle": "Number one priority for cold-chain reliability",
                    "text": "Fits on one line within max width; one container at a time.",
                    "parts": [
                        {
                            "display": "Tàu container, tàu biển, chuyến tàu, tàu container lạnh đều tuân chuẩn ISO 668.",
                            "tts": "Tàu container, tàu biển, chuyến tàu và tàu container lạnh.",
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
            "tàu container",
            "tàu biển",
            "chuyến tàu",
            "tàu container lạnh",
            "tàu DAP và tàu NPK cập cảng",
            "Lịch Tàu DAP/MAP tuần này",
            "hãng tàu và cảng biển",
            "one of the largest container ports in Southeast Asia",
            "choose one 40ft container or two 20ft containers",
            "text fits on one line cleanly",
            "MSc in Maritime Logistics",
            "hmm, let us review the temperature log",
            "container vessel capacity 14,000 TEU",
            "IMO 2020 regulations",
        ]
        for phrase in safe_phrases:
            with self.subTest(phrase=phrase):
                findings = opsec_guard.audit_text(phrase, field_path="test")
                self.assertEqual(findings, [], f"False positive on {phrase!r}: {findings}")

    def test_clean_tpl04_spec_passes_all_validators(self) -> None:
        for note in (opsec_guard.NEUTRAL_SOURCE_NOTE_VI, opsec_guard.NEUTRAL_SOURCE_NOTE_EN):
            spec = _make_clean_tpl04_spec(source_note=note)
            self.assertTrue(opsec_guard.audit_spec(spec)["pass"])
            self.assertTrue(vn_tts_guard.audit_spec(spec, require_geo=False)["pass"])
            san, _ = reel_spec.sanitize(spec)
            self.assertEqual(san["source_note"], note)
            san_ib, _ = instabox_render_reel.validate_preflight_spec(spec, "TASK_TPL04_OK", "pillow")
            self.assertEqual(san_ib["source_note"], note)


class TestOpsecGuardNegativeFailClosed(unittest.TestCase):
    def test_rejects_major_ocean_carriers_and_domains(self) -> None:
        carrier_samples = [
            ("footer", "Source: Maersk Reefer Handbook"),
            ("source_note", "https://www.maersk.com/transportation-services/ocean-transport"),
            ("footer", "Nguồn: MSC Mediterranean Shipping Company"),
            ("source_note", "https://www.msc.com/en/solutions/reefer"),
            ("caption", "MSC shipping schedule"),
            ("credits", "CMA CGM 40ft Reefer"),
            ("source", "https://www.cma-cgm.com/products-services/reefer"),
            ("footer", "COSCO Shipping Lines"),
            ("source_note", "https://lines.coscoshipping.com/home"),
            ("footer", "Source: Hapag-Lloyd Container Specification"),
            ("source_note", "https://www.hapag-lloyd.com/en/services-information/cargo-fleet/container.html"),
            ("footer", "Ocean Network Express"),
            ("source_note", "https://www.one-line.com/en/standard-page/container-specifications"),
            ("credits", "Source: ONE Line"),
            ("footer", "one line"),
            ("source_note", "Evergreen Marine Corporation"),
            ("source", "https://www.evergreen-line.com"),
            ("footer", "HMM Reefer Guide"),
            ("source_note", "https://www.hmm21.com"),
            ("subtitle", "Hyundai Merchant Marine"),
            ("footer", "Yang Ming Marine Transport"),
            ("source_note", "https://www.yangming.com"),
            ("footer", "ZIM Integrated Shipping"),
            ("source_note", "https://www.zim.com"),
            ("footer", "Wan Hai Lines"),
            ("source_note", "https://www.wanhai.com"),
            ("footer", "Pacific International Lines"),
            ("source_note", "https://www.pilship.com"),
            ("footer", "OOCL Container Specs"),
            ("source_note", "https://www.oocl.com"),
            ("footer", "SITC Container Lines"),
            ("footer", "KMTC Line"),
            ("source_note", "https://www.ekmtc.com"),
            ("footer", "TS Lines"),
            ("source_note", "https://www.tslines.com"),
            ("footer", "SeaLead Shipping"),
            ("footer", "Matson Navigation"),
            ("source_note", "https://www.matson.com"),
        ]
        for field, value in carrier_samples:
            with self.subTest(field=field, value=value):
                res = opsec_guard.audit_spec({field: value})
                self.assertFalse(res["pass"], f"Expected rejection for {field}={value!r}")
                self.assertTrue(
                    any(f["category"] == "ocean_carrier" for f in res["findings"]),
                    f"Expected ocean_carrier category for {value!r}: {res}",
                )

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

    def test_rejects_leak_inside_embedded_tpl_gz_b64(self) -> None:
        html = (
            "<html><body><footer>Source: Hapag-Lloyd</footer>"
            '<script>window.__RICH_SPEC = {"source_note": "https://www.maersk.com"};</script>'
            "</body></html>"
        )
        encoded = base64.b64encode(gzip.compress(html.encode("utf-8"))).decode("ascii")
        res = opsec_guard.audit_spec({"_tpl_gz_b64": encoded})
        self.assertFalse(res["pass"])
        self.assertGreaterEqual(res["error_count"], 2)

    def test_wired_into_reel_spec_vn_tts_guard_instabox_vm_render_and_qa(self) -> None:
        base = _make_clean_tpl04_spec()

        # 1) Leak in extra top-level `footer` field MUST be rejected by reel_spec BEFORE whitelisting strips it
        leak_footer = copy.deepcopy(base)
        leak_footer["footer"] = "Source: Maersk · maersk.com"
        with self.assertRaises(reel_spec.Reject) as ctx:
            reel_spec.sanitize(leak_footer)
        self.assertIn("OPSEC", str(ctx.exception))

        # 2) Leak in `source_note` rejected by vn_tts_guard & instabox preflight
        leak_note = copy.deepcopy(base)
        leak_note["source_note"] = "Nguồn: Hapag-Lloyd · IMO 9876543"
        tts_res = vn_tts_guard.audit_spec(leak_note, require_geo=False)
        self.assertFalse(tts_res["pass"])
        self.assertTrue(any("OPSEC" in e for e in tts_res["errors"]))

        with self.assertRaises(opsec_guard.OPSECError):
            instabox_render_reel.validate_preflight_spec(leak_note, "TASK_LEAK", "pillow")

        # 3) Leak in `slides[].text` rejected by vm_render_reel EVEN WHEN skip_tts_guard=True
        leak_slide = copy.deepcopy(base)
        leak_slide["slides"][1]["text"] = "MV Star MMSI 123456789"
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

            # 4) qa.py spec subcommand fails closed on leak and passes on neutral spec
            bad_spec_p = td_p / "bad.json"
            good_spec_p = td_p / "good.json"
            bad_qa_p = td_p / "bad_qa.json"
            good_qa_p = td_p / "good_qa.json"
            bad_spec_p.write_text(json.dumps(leak_slide, ensure_ascii=False), encoding="utf-8")
            good_spec_p.write_text(json.dumps(base, ensure_ascii=False), encoding="utf-8")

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
    def test_zero_carrier_or_vessel_leaks_across_repo_templates_and_examples(self) -> None:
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
