"""3-frame layout voting: widest corner-chat box wins."""
import clipapp as core


def test_vote_widest_corner_box(tmp_path):
    from PIL import Image, ImageDraw
    d = tmp_path / "frames"
    d.mkdir()
    # Two frames with a chat-like text block, one without.
    for i, chat in [(1, True), (2, True), (3, False)]:
        img = Image.new("RGB", (480, 270), (10, 30, 30))
        if chat:
            dr = ImageDraw.Draw(img)
            for r in range(6):
                dr.text((10, 200 + r * 10), "@user: hello world line",
                        fill=(255, 255, 255))
        img.save(d / f"{i}.png")
    boxes = [core._corner_chat_box(str(d / f"{n}.png")) for n in (1, 2, 3)]
    assert boxes[0] is not None and boxes[1] is not None
    assert boxes[2] is None
    widest = core._vote_corner_box([str(d / f"{n}.png") for n in (1, 2, 3)])
    assert widest is not None
    assert (widest[2] - widest[0]) >= (boxes[0][2] - boxes[0][0])


def test_vote_all_none_returns_none(tmp_path):
    from PIL import Image
    d = tmp_path
    for n in (1, 2):
        Image.new("RGB", (480, 270), (0, 0, 0)).save(d / f"{n}.png")
    assert core._vote_corner_box([str(d / "1.png"), str(d / "2.png")]) is None


def test_vote_single_path_passthrough(tmp_path):
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (480, 270), (10, 30, 30))
    dr = ImageDraw.Draw(img)
    for r in range(6):
        dr.text((10, 200 + r * 10), "@user: hello world line", fill=(255, 255, 255))
    p = tmp_path / "1.png"
    img.save(p)
    assert core._vote_corner_box([str(p)]) == core._corner_chat_box(str(p))
