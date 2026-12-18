from .config import HOST, PORT
import uvicorn


def main() -> None:
    uvicorn.run("backend.main:app", host=HOST, port=PORT, reload=False)


if __name__ == "__main__":
    main()
