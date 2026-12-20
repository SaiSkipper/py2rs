# expect: stop
d = {"a": 1, "b": 2}
for k in d:
    print(k)
    del d["b"]
    d["c"] = 3
