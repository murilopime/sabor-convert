"""Gera icone.ico e ui/icone.png a partir de icone_fonte.png (a imagem do personagem)."""
from PIL import Image

src = Image.open("icone_fonte.png").convert("RGBA")
w, h = src.size
s = min(w, h)
src = src.crop(((w - s) // 2, (h - s) // 2, (w - s) // 2 + s, (h - s) // 2 + s))  # deixa quadrada
big = src.resize((256, 256), Image.LANCZOS)
big.save("icone.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
big.save("ui/icone.png")
print("ok")
