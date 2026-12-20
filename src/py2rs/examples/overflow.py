# Python ints never overflow; py2rs uses 64-bit ints and stops with a
# clear message instead of printing a wrong number.
# expect: stop (21! needs more than 64 bits)

def factorial(n: int) -> int:
    result = 1
    for k in range(2, n + 1):
        result *= k
    return result


for n in range(18, 24):
    print(n, factorial(n))
