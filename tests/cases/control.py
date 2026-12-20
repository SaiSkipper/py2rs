# Control flow, short-circuiting and evaluation order.
def trace(label: str, value: int) -> int:
    print("eval", label)
    return value


def is_prime(n: int) -> bool:
    if n < 2:
        return False
    i = 2
    while i * i <= n:
        if n % i == 0:
            return False
        i += 1
    return True


print([n for n in range(40) if is_prime(n)])
for n in range(10, 14):
    for d in range(2, n):
        if n % d == 0:
            print(n, "=", d, "*", n // d)
            break
    else:
        print(n, "is prime")
k = 0
while k < 3:
    k += 1
    if k == 2:
        continue
    print("k", k)
else:
    print("while done")
print(trace("a", 0) and trace("b", 1), trace("c", 2) or trace("d", 3), trace("e", 0) or trace("f", 0))
print(1 < trace("mid", 2) < 3, 5 < trace("mid2", 2) < trace("never", 9))
x = "" or "default"
y = "set" and "second"
z = [] or [1]
print(x, y, z, 0 or 5, 3 and 0, 0.0 or 2.5)
label = "big" if trace("cond", 10) > 5 else "small"
print(label)


def classify(n: int) -> str:
    if n < 0:
        return "negative"
    elif n == 0:
        return "zero"
    elif n < 10:
        return "small"
    else:
        return "large"


print([classify(n) for n in [-5, 0, 7, 99]])


def collatz(n: int) -> int:
    steps = 0
    while True:
        if n == 1:
            break
        n = n // 2 if n % 2 == 0 else 3 * n + 1
        steps += 1
    return steps


print(collatz(27), max(range(1, 30), key=collatz))


def describe(n: int) -> str:
    if n % 15 == 0:
        result = "FizzBuzz"
    elif n % 3 == 0:
        result = "Fizz"
    elif n % 5 == 0:
        result = "Buzz"
    else:
        result = str(n)
    return result


print(" ".join(describe(i) for i in range(1, 16)))
found = -1
for i, ch in enumerate("hello world"):
    if ch == "w":
        found = i
        break
print(found)


def f(a: int, b: int = 10, c: str = "x") -> str:
    return f"{a}-{b}-{c}"


print(f(1), f(1, 2), f(1, c="z"), f(c=trace("kc", 3) * "c", a=trace("ka", 1)), f(b=5, a=0))
assert is_prime(7), "seven is prime"
print("done")
