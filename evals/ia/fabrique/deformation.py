"""Une page rendue par nous, photographiée comme par un téléphone (plan des évaluations, § 2) : posée de
travers sur une table, avec son ombre, ses plis, un reflet, un flou de bougé, du bruit, des bords coupés et un
JPEG de qualité moyenne.

Tout tirage passe par la graine (le bruit aussi : `Image.effect_noise` tire hors d'elle) et le JPEG n'a ni
EXIF ni date : même page, même graine, mêmes octets. Pillow seul : numpy, que le plan prévoyait, n'apporte
rien à ces transformations.
"""

import random
from io import BytesIO
from typing import Final

from PIL import Image, ImageChops, ImageDraw, ImageFilter

PHOTO_SIZE: Final = (1200, 1600)
_TILT_DEGREES: Final = 8.0
# Chaque coin du cadre rentre d'au plus 5 % (la perspective), chaque bord perd au plus 3 % (le recadrage) : la
# page, tournée, tient dans 78 % de la photo et reste à 8 % des bords, et ni l'un ni l'autre ne mord sur elle.
_PAGE_SHARE: Final = 0.78
_PERSPECTIVE_SHARE: Final = 0.05
_CROP_SHARE: Final = 0.03
_EDGE_SHARE: Final = _PERSPECTIVE_SHARE + _CROP_SHARE
_TABLES: Final = ((122, 93, 66), (164, 128, 92), (88, 88, 92), (196, 192, 184), (54, 62, 58))
# Le flou de bougé : une traînée de cinq pixels, dans l'une des quatre directions.
_STREAKS: Final = tuple(
    ImageFilter.Kernel((5, 5), [1.0 if index in cells else 0.0 for index in range(25)], scale=5)
    for cells in ({10, 11, 12, 13, 14}, {2, 7, 12, 17, 22}, {0, 6, 12, 18, 24}, {4, 8, 12, 16, 20})
)


def photograph(page: Image.Image, seed: int) -> bytes:
    rng = random.Random(seed)  # noqa: S311 : un tirage rejouable, rien de secret
    scene = _on_table(_creased(page.convert("RGB"), rng), rng)
    scene = _in_perspective(scene, rng)
    scene = _with_reflection(scene, rng)
    scene = scene.filter(rng.choice(_STREAKS))
    scene = _noisy(scene, rng)
    scene = _cropped(scene, rng)
    photo = BytesIO()
    scene.save(photo, "JPEG", quality=rng.randint(55, 85))
    return photo.getvalue()


def _creased(page: Image.Image, rng: random.Random) -> Image.Image:
    """Deux à cinq plis d'un bord à l'autre, à peine plus sombres que le papier."""
    width, height = page.size
    folds = Image.new("L", page.size, 255)
    draw = ImageDraw.Draw(folds)
    for _ in range(rng.randint(2, 5)):
        draw.line(
            [(0, rng.randrange(height)), (width, rng.randrange(height))],
            fill=rng.randint(200, 235),
            width=rng.randint(1, 3),
        )
    folds = folds.filter(ImageFilter.GaussianBlur(1.5))
    return ImageChops.multiply(page, Image.merge("RGB", (folds, folds, folds)))


def _on_table(page: Image.Image, rng: random.Random) -> Image.Image:
    """La page tournée, réduite pour tenir dans la photo, posée sur la table avec son ombre."""
    tilted = page.convert("RGBA").rotate(
        rng.uniform(-_TILT_DEGREES, _TILT_DEGREES), resample=Image.Resampling.BICUBIC, expand=True
    )
    width, height = PHOTO_SIZE
    scale = min(_PAGE_SHARE * width / tilted.width, _PAGE_SHARE * height / tilted.height)
    tilted = tilted.resize(
        (round(tilted.width * scale), round(tilted.height * scale)), Image.Resampling.LANCZOS
    )
    left = rng.randint(round(_EDGE_SHARE * width), round((1 - _EDGE_SHARE) * width) - tilted.width)
    top = rng.randint(round(_EDGE_SHARE * height), round((1 - _EDGE_SHARE) * height) - tilted.height)
    mask = tilted.getchannel("A")
    shadow = Image.new("L", PHOTO_SIZE, 0)
    shadow.paste(mask, (left + rng.randint(8, 24), top + rng.randint(8, 24)))
    shadow = shadow.filter(ImageFilter.GaussianBlur(rng.uniform(8, 18))).point(lambda value: value * 6 // 10)
    table = Image.new("RGB", PHOTO_SIZE, rng.choice(_TABLES))
    table.paste((0, 0, 0), mask=shadow)
    table.paste(tilted.convert("RGB"), (left, top), mask)
    return table


def _in_perspective(scene: Image.Image, rng: random.Random) -> Image.Image:
    """Le téléphone penché : chaque coin du cadre rentre d'une part tirée, ce quadrilatère emplit la photo."""
    width, height = scene.size

    def inset(length: int) -> float:
        return rng.uniform(0, _PERSPECTIVE_SHARE) * length

    corners = (
        (inset(width), inset(height)),
        (inset(width), height - inset(height)),
        (width - inset(width), height - inset(height)),
        (width - inset(width), inset(height)),
    )
    return scene.transform(
        scene.size,
        Image.Transform.QUAD,
        [coordinate for corner in corners for coordinate in corner],
        resample=Image.Resampling.BICUBIC,
    )


def _with_reflection(scene: Image.Image, rng: random.Random) -> Image.Image:
    """Une tache de lumière, large et floue, comme celle d'une lampe au plafond."""
    width, height = scene.size
    x, y = rng.randrange(width), rng.randrange(height)
    radius = rng.randint(width // 8, width // 3)
    glare = Image.new("L", scene.size, 0)
    ImageDraw.Draw(glare).ellipse((x - radius, y - radius, x + radius, y + radius), fill=rng.randint(60, 140))
    glare = glare.filter(ImageFilter.GaussianBlur(radius // 2))
    return Image.composite(Image.new("RGB", scene.size, "white"), scene, glare)


def _noisy(scene: Image.Image, rng: random.Random) -> Image.Image:
    grain = Image.frombytes("L", scene.size, rng.randbytes(scene.width * scene.height))
    return Image.blend(scene, Image.merge("RGB", (grain, grain, grain)), rng.uniform(0.03, 0.08))


def _cropped(scene: Image.Image, rng: random.Random) -> Image.Image:
    width, height = scene.size

    def margin(length: int) -> int:
        return rng.randint(0, round(_CROP_SHARE * length))

    return scene.crop((margin(width), margin(height), width - margin(width), height - margin(height)))
