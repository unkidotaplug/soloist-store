from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import types
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from soloist_agent.product_composite import _segmentation_session, compose_product_photo


class ProductCompositeTests(unittest.TestCase):
    def test_uses_clean_decontaminated_mask_and_reuses_model_session(self) -> None:
        source = Image.new("RGB", (100, 100), "white")
        source_buffer = BytesIO()
        source.save(source_buffer, format="JPEG")
        output_buffer = BytesIO()
        product = Image.new("RGBA", (100, 100), (170, 40, 30, 0))
        for y in range(10, 90):
            for x in range(20, 80):
                product.putpixel((x, y), (170, 40, 30, 255))
        product.save(output_buffer, format="PNG")

        session = object()
        new_session = Mock(return_value=session)
        remove = Mock(return_value=output_buffer.getvalue())
        fake_rembg = types.SimpleNamespace(new_session=new_session, remove=remove)
        _segmentation_session.cache_clear()
        with TemporaryDirectory() as temp_dir, patch.dict(sys.modules, {"rembg": fake_rembg}):
            background_path = Path(temp_dir) / "background.jpg"
            Image.new("RGB", (100, 100), "white").save(background_path)
            compose_product_photo(source_buffer.getvalue(), background_path)
            compose_product_photo(source_buffer.getvalue(), background_path)

        self.assertEqual(new_session.call_count, 1)
        self.assertEqual(remove.call_count, 2)
        self.assertEqual(new_session.call_args.args, ("birefnet-general-lite",))
        for call in remove.call_args_list:
            self.assertIs(call.kwargs["session"], session)
            self.assertTrue(call.kwargs["post_process_mask"])
            self.assertTrue(call.kwargs["decontaminate"])
            self.assertFalse(call.kwargs.get("alpha_matting", False))
        _segmentation_session.cache_clear()

    def test_unreliable_full_frame_mask_preserves_original_photo(self) -> None:
        source_buffer = BytesIO()
        Image.new("RGB", (100, 100), (220, 20, 30)).save(source_buffer, format="JPEG")
        output_buffer = BytesIO()
        Image.new("RGBA", (100, 100), (20, 220, 30, 255)).save(output_buffer, format="PNG")

        fake_rembg = types.SimpleNamespace(
            new_session=Mock(return_value=object()),
            remove=Mock(return_value=output_buffer.getvalue()),
        )
        _segmentation_session.cache_clear()
        with TemporaryDirectory() as temp_dir, patch.dict(sys.modules, {"rembg": fake_rembg}):
            background_path = Path(temp_dir) / "background.jpg"
            Image.new("RGB", (100, 100), "white").save(background_path)
            result = compose_product_photo(source_buffer.getvalue(), background_path)

        center = Image.open(BytesIO(result)).convert("RGB").getpixel((50, 43))
        self.assertGreater(center[0], center[1] + 100)
        self.assertGreater(center[0], center[2] + 100)
        _segmentation_session.cache_clear()


if __name__ == "__main__":
    unittest.main()
