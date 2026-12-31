# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import OrcaSlicer_M1D_Compatibility as m
from test_core import fixture,tc

# ============================================================
# LARGE FILE
# ============================================================

class LargeFile(unittest.TestCase):

    # Verify packed motion retains calculations.
    def test_packed_motion_retains_calculations(self):
        moves=[(1,10.,20.,100.,(1.,0.,0.,0.),5.),(3,5.,30.,1000.,(0.,1.,0.,0.),5.),(6,2.,30.,100.,(0.,0.,0.,1.),5.)]
        packed=m._PackedMoves()
        for x in moves:packed.append(x)
        self.assertEqual(list(packed),moves)
        for breaks in (set(),{2},{4}):
            expected=m.motion_timing(moves,breaks)
            dense=m.motion_timing(packed,breaks,line_count=8)
            self.assertEqual(list(dense),[expected.get(i,0) for i in range(8)])

    # Verify packed segments preserve unknown width.
    def test_packed_segments_preserve_unknown_width(self):
        seg=m._PackedSegments()
        expected=[(1,0.,0.,2.,3.,None),(2,2.,3.,4.,5.,.4)]
        for x in expected:seg.append(x)
        self.assertEqual(list(seg),expected)

    # Verify stream checks unicode and newlines.
    def test_stream_checks_unicode_and_newlines(self):
        with tempfile.TemporaryDirectory() as d,patch.object(m,"_IO_CHUNK",3):
            p=Path(d)/"test.gcode"
            p.write_bytes(b"\xef\xbb\xbf"+ "Aé\r\nB\rC\n😀".encode())
            source=m.read_source(p)
            self.assertEqual(source,"Aé\nB\nC\n😀")
            self.assertTrue(m.source_matches(p,source))
            self.assertFalse(m.source_matches(p,source[:-1]))
            self.assertFalse(m.source_matches(p,source+"!"))
            candidate=source+"\n; verified\n"
            h=hashlib.sha256(candidate.encode()).hexdigest()
            self.assertEqual(m.text_sha256(candidate),h)
            m.atomic_candidate_write(p,source,candidate,{"sha256":h})
            self.assertEqual(p.read_bytes(),candidate.encode())
            self.assertEqual(m.file_sha256(p),h)

    # Verify write failure preserves source.
    def test_write_failure_preserves_source(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"test.gcode";p.write_text("first\n")
            with self.assertRaisesRegex(m.ReviewError,"verification failed"):
                m.atomic_candidate_write(p,"first\n","second\n",{"sha256":"bad"})
            self.assertEqual(p.read_text(),"first\n")
            self.assertEqual(list(Path(d).iterdir()),[p])

    # Verify no size gate.
    def test_no_size_gate(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"test.gcode";p.write_text("test")
            with patch.object(Path,"stat",side_effect=AssertionError("No file size check")):
                self.assertEqual(m.read_source(p),"test")

    # Verify all modes with packed scan.
    def test_all_modes_with_packed_scan(self):
        for mode in ("Multi","Single","Copy","Mirror"):
            source=fixture(tc(0,1) if mode=="Multi" else "")
            report,analysis=m.prepare_gcode(source,m.Selection.default(mode))
            output,validation=m.render_candidate(source,report,source_analysis=analysis)
            self.assertIn("; M1D_PROCESSING_STATUS: SUCCESS",output)
            self.assertTrue(validation["motion_preserved"])
