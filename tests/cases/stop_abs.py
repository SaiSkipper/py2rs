# expect: stop (abs of the smallest i64 needs 64 bits plus one)
def smallest() -> int:
    return -9223372036854775807 - 1


low = smallest()
print("before", low)
print(abs(low))
