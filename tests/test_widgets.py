import tkinter as tk
import unittest

from widgets import (
    THEME,
    format_filter_badge,
    render_filter_canvas,
    render_scope_canvas,
    render_smeter_canvas,
)


class FakeCanvas:
    def __init__(self, height=200, width=600):
        self.lines = []
        self.texts = []
        self.rectangles = []
        self.polygons = []
        self.ovals = []
        self.deletions = []
        self.raised_tags = []
        self.height = height
        self.width = width

    def delete(self, *_args):
        self.deletions.append(_args)

    def tag_raise(self, tag):
        self.raised_tags.append(tag)

    def winfo_width(self):
        return self.width

    def winfo_height(self):
        return self.height

    def create_line(self, *args, **kwargs):
        self.lines.append((args, kwargs))

    def create_text(self, *args, **kwargs):
        self.texts.append((args, kwargs))

    def create_rectangle(self, *args, **kwargs):
        self.rectangles.append((args, kwargs))

    def create_polygon(self, *args, **kwargs):
        self.polygons.append((args, kwargs))

    def create_oval(self, *args, **kwargs):
        self.ovals.append((args, kwargs))


class FilterCanvasLabelTests(unittest.TestCase):
    def test_pbt_and_if0_labels_stay_inside_narrow_canvas_and_do_not_overlap(self):
        canvas = FakeCanvas(height=104, width=220)

        render_filter_canvas(canvas, "USB", "FIL1", (1, 8))

        pbt_boxes = [
            args for args, options in canvas.rectangles
            if "filter_pbt_label" in options.get("tags", ())
        ]
        self.assertEqual(len(pbt_boxes), 2)
        pbt_boxes.sort(key=lambda box: box[0])
        self.assertGreaterEqual(pbt_boxes[0][0], 0)
        self.assertLessEqual(pbt_boxes[-1][2], canvas.width)
        self.assertLessEqual(pbt_boxes[0][2], pbt_boxes[1][0])

        if0_box = next(
            args for args, options in canvas.rectangles
            if "filter_if0_label" in options.get("tags", ())
        )
        self.assertGreaterEqual(if0_box[0], 0)
        self.assertLessEqual(if0_box[2], canvas.width)
        self.assertLessEqual(if0_box[3], canvas.height)

        pbt_labels = {
            options["text"]: args
            for args, options in canvas.texts
            if options.get("text") in ("P1", "P2")
        }
        self.assertEqual(set(pbt_labels), {"P1", "P2"})
        self.assertNotEqual(pbt_labels["P1"][0], pbt_labels["P2"][0])

    def test_active_pbt_lines_have_contrasting_outlines_and_are_raised(self):
        canvas = FakeCanvas()

        render_filter_canvas(canvas, "USB", "FIL1", (180, 180))

        p2_curve_lines = [
            (args, options)
            for args, options in canvas.lines
            if "pbt2_curve" in options.get("tags", ())
        ]
        self.assertEqual(len(p2_curve_lines), 2)
        outline_args, outline_options = p2_curve_lines[0]
        color_args, color_options = p2_curve_lines[1]
        self.assertEqual(outline_args, color_args)
        self.assertEqual(outline_options["fill"], "#241206")
        self.assertEqual(outline_options["width"], 4)
        self.assertEqual(color_options["fill"], "#ffb38a")
        self.assertEqual(color_options["width"], 2)

        if0_lines = [
            options for _args, options in canvas.lines
            if "filter_if0" in options.get("tags", ())
        ]
        self.assertEqual(len(if0_lines), 2)
        self.assertEqual(if0_lines[0]["fill"], "#241206")
        self.assertEqual(if0_lines[1]["fill"], "#ffd166")
        self.assertIn("filter_overlay", canvas.raised_tags)
        self.assertTrue(
            all(
                "filter_overlay" in options.get("tags", ())
                for _args, options in canvas.texts + canvas.rectangles
                if "filter_pbt_label" in options.get("tags", ())
                or "filter_if0_label" in options.get("tags", ())
            )
        )

class ScopeClusterOverlayTests(unittest.TestCase):
    def test_spots_are_labeled_at_frequency_and_out_of_span_spots_are_hidden(self):
        canvas = FakeCanvas()
        render_scope_canvas(
            canvas,
            [(14_000_000, 50), (14_010_000, 80)],
            14_000_000,
            10,
            [
                {"dx": "EA1ABC", "freq": 14005.0},
                {"dx": "F5ABC", "freq": 14020.0},
            ],
        )

        labels = [item[1]["text"] for item in canvas.texts if "text" in item[1]]
        self.assertIn("EA1ABC", labels)
        self.assertNotIn("F5ABC", labels)
        self.assertEqual(
            next(item[1]["tags"] for item in canvas.texts if item[1].get("text") == "EA1ABC"),
            ("dx_spot_label", "dxspot_14005000"),
        )

        markers = [
            item[0][0]
            for item in canvas.lines
            if item[1].get("fill") == THEME["scope_spot"]
        ]
        self.assertEqual(markers, [442])
        self.assertEqual(
            next(
                item[1]["tags"] for item in canvas.lines
                if item[1].get("fill") == THEME["scope_spot"]
            ),
            ("dx_spot_marker", "dxspot_14005000"),
        )

    def test_redraw_clears_previous_canvas_items_before_repainting(self):
        canvas = FakeCanvas()

        for _ in range(2):
            render_scope_canvas(
                canvas,
                [(14_000_000, 50), (14_010_000, 80)],
                14_000_000,
                10,
            )

        self.assertEqual(canvas.deletions, [("all",), ("all",)])

    def test_close_spots_use_larger_labels_on_separate_vertical_lanes(self):
        canvas = FakeCanvas()
        render_scope_canvas(
            canvas,
            [(14_000_000, 50), (14_010_000, 80)],
            14_000_000,
            10,
            [
                {"dx": "EA1ABC", "freq": 14000.0},
                {"dx": "F5XYZ", "freq": 14000.1},
            ],
        )

        labels = [
            item for item in canvas.texts
            if "dx_spot_label" in item[1].get("tags", ())
        ]
        self.assertEqual(len(labels), 2)
        self.assertTrue(all(item[1]["font"][1] == 10 for item in labels))
        self.assertTrue(all(item[1]["fill"] == "#ffffff" for item in labels))
        self.assertNotEqual(labels[0][0][1], labels[1][0][1])

        label_boxes = [
            item[0] for item in canvas.rectangles
            if "dx_spot_label" in item[1].get("tags", ())
        ]
        self.assertEqual(len(label_boxes), 2)
        self.assertTrue(all(box[3] - box[1] == 20 for box in label_boxes))

    def test_continuous_trace_and_frequency_callout_cards_are_drawn(self):
        canvas = FakeCanvas()
        render_scope_canvas(
            canvas,
            [(14_000_000, 30), (14_005_000, 180), (14_010_000, 40)],
            14_005_000,
            10,
            [{"dx": "IU3LZ", "freq": 14005.0}],
        )

        self.assertTrue(
            any("scope_area" in item[1].get("tags", ()) for item in canvas.polygons)
        )
        self.assertTrue(
            any("scope_trace" in item[1].get("tags", ()) for item in canvas.lines)
        )
        card_texts = [
            item[1].get("text")
            for item in canvas.texts
            if "dx_spot_card" in item[1].get("tags", ())
        ]
        self.assertIn("14005.0 kHz", card_texts)

        gradient_fills = [
            item[1].get("fill")
            for item in canvas.polygons
            if "scope_area" in item[1].get("tags", ())
        ]
        self.assertEqual(gradient_fills, ["#2de0a5"])

    def test_real_tk_canvas_renders_1px_vertical_photoimage_gradients_and_reuses_cache(self):
        root = tk.Tk()
        root.withdraw()
        try:
            scope_canvas = tk.Canvas(root, width=320, height=150, bg=THEME["surface"])
            filter_canvas = tk.Canvas(root, width=260, height=120, bg=THEME["surface"])
            root.update_idletasks()

            render_scope_canvas(
                scope_canvas,
                [(14_000_000, 30), (14_005_000, 180), (14_010_000, 40)],
                14_005_000,
                10,
                [{"dx": "IU3LZ", "freq": 14005.0}],
            )
            scope_img = scope_canvas._gradient_images["scope"][1]
            self.assertGreater(scope_img.height(), 10)
            self.assertEqual(scope_img.get(0, 0), (0x2D, 0xE0, 0xA5))
            self.assertEqual(
                scope_img.get(0, scope_img.height() - 1), (0x0C, 0x22, 0x1C)
            )

            render_filter_canvas(filter_canvas, "USB", "FIL1", (128, 128))
            centered_img = filter_canvas._gradient_images["filter"][1]
            self.assertEqual(centered_img.get(0, 0), (0x3B, 0x82, 0xF6))

            render_filter_canvas(filter_canvas, "USB", "FIL1", (180, 180))
            shifted_img = filter_canvas._gradient_images["filter"][1]
            self.assertEqual(shifted_img.get(0, 0), (0x9B, 0x65, 0x38))
            self.assertEqual(
                shifted_img.get(0, shifted_img.height() - 1), (0x17, 0x10, 0x0B)
            )
            self.assertNotEqual(centered_img.get(0, 0), shifted_img.get(0, 0))
        finally:
            root.destroy()


class SMeterCanvasTests(unittest.TestCase):
    def test_graph_fits_a_compact_canvas_height(self):
        canvas = FakeCanvas(height=34)

        render_smeter_canvas(canvas, last_s_raw=180, peak_s_raw=220)

        y_coordinates = [
            coordinate
            for args, _kwargs in canvas.lines + canvas.rectangles
            for coordinate in args[1::2]
        ]
        y_coordinates.extend(args[1] for args, _kwargs in canvas.texts)
        self.assertLessEqual(max(y_coordinates), canvas.height)


class FilterBadgeFormattingTests(unittest.TestCase):
    def test_formats_khz_and_hz_filter_badges(self):
        self.assertEqual(format_filter_badge("USB-D", "FIL1"), "FIL1 [3.0 kHz]")
        self.assertEqual(format_filter_badge("CW", "FIL2"), "FIL2 [250 Hz]")
        self.assertEqual(format_filter_badge("CW-R", "FIL3"), "FIL3 [1.2 kHz]")
