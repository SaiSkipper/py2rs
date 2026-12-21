# expect: stop (the sum needs more than 64 bits)
big = [4611686018427387904, 4611686018427387903, 1]
print(sum(big[:2]))
print(sum(big))
