from pathlib import Path
from shutil import copytree


ROOT = Path(__file__).resolve().parent
STATIC_SOURCE = ROOT / "frontend" / "static"
PUBLIC_STATIC = ROOT / "public" / "static"


def main():
    copytree(STATIC_SOURCE, PUBLIC_STATIC, dirs_exist_ok=True)


if __name__ == "__main__":
    main()
