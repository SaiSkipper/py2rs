# Functions that share a name with one of py2rs's helpers, or with Rust's main.


def fixed(x: float) -> str:
    return f"{x:.2f}!"


def index(a: list[int], i: int) -> int:
    return a[i]


def floor_div(a: int, b: int) -> int:
    return a // b


def py_mod(a: int, b: int) -> int:
    return a % b


def enter(n: int) -> int:
    if n <= 0:
        return 0
    return n + enter(n - 1)


def main() -> None:
    xs = [1, 2, 3]
    fixed_ = 0.5
    print(fixed(2.5), fixed(fixed_), index(xs, 1), xs[-1], floor_div(-7, 2), -9 // 4)
    print(py_mod(-7, 3), -7 % 3, enter(10), round(2.5), f"{1 / 3:.3f}")


main()
