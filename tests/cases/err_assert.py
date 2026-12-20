def check(x: int) -> None:
    assert x > 0, f"bad value {x}"
    print("ok", x)


check(3)
check(-1)
