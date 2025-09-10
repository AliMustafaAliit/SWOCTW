# self_test.py

from PIL import Image, ImageDraw
import numpy as np
from app import _count_black_pixels, PIXELS_PER_CM_SQUARED

def run_case(name, w, h, painter, expect_mm2=None, expect_black=None, tol=0.5):
    img = Image.new("RGB", (w, h), "white")
    painter(img)
    bp, tp = _count_black_pixels(img, black_on_white=True)
    area_cm2 = bp / PIXELS_PER_CM_SQUARED
    area_mm2 = area_cm2 * 100.0

    ok = True
    notes = []
    if expect_mm2 is not None:
        ok = ok and abs(area_mm2 - expect_mm2) < tol
        notes.append(f"expected {expect_mm2} mm², got {round(area_mm2,3)}")
    if expect_black is not None:
        ok = ok and (bp == expect_black)
        notes.append(f"expected {expect_black} px, got {bp}")

    status = "✔" if ok else "❌"
    print(f"[{status}] {name}: " + ", ".join(notes))
    return ok

def main():
    tests_ok = True

    # 1) 100x100 أسود بالكامل => 100 mm²
    tests_ok &= run_case(
        "Full black 100x100",
        100, 100,
        lambda im: im.paste("black", (0, 0, 100, 100)),
        expect_mm2=100.0
    )

    # 2) نصف أسود (50%) => 50 mm²
    def half(im):
        im.paste("black", (0, 0, im.size[0]//2, im.size[1]))
    tests_ok &= run_case("Half black", 100, 100, half, expect_mm2=50.0)

    # 3) 127x100 أسود => 127 mm²
    tests_ok &= run_case(
        "Target 127 mm²",
        127, 100,
        lambda im: im.paste("black", (0, 0, 127, 100)),
        expect_mm2=127.0
    )

    # 4) بكسل رمادي (50,50,50) يعتبر أسود
    def grey(im):
        px = Image.new("RGB", (1, 1), (50, 50, 50))
        im.paste(px, (0, 0))
    tests_ok &= run_case("Grey threshold", 1, 1, grey, expect_black=1)

    # 5) دائرة داخل 100x100 (مساحة ≈ πr² ≈ 3.14*50² = 7850 px => 78.5 mm²)
    def circle(im):
        draw = ImageDraw.Draw(im)
        draw.ellipse((0, 0, 100, 100), fill="black")
    tests_ok &= run_case("Black circle radius=50", 100, 100, circle, expect_mm2=78.5, tol=1.0)

    # 6) نمط شطرنج 2×2 داخل 100x100 => نصف البكسلات سوداء => 50 mm²
    def checker(im):
        px = im.load()
        for y in range(im.size[1]):
            for x in range(im.size[0]):
                if (x + y) % 2 == 0:
                    px[x, y] = (0, 0, 0)
    tests_ok &= run_case("Checkerboard", 100, 100, checker, expect_mm2=50.0, tol=1.0)

    print("\n=== RESULT ===")
    if tests_ok:
        print("✔ All self-tests passed")
    else:
        print("❌ Some tests failed")

if __name__ == "__main__":
    main()
