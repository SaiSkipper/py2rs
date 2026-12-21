# expect: stop (3 ** 64 needs more than 64 bits)
x = 3
for step in range(6):
    x = x ** 2
    print(step, x)
