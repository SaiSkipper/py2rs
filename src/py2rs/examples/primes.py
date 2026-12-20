def sieve(limit: int) -> list[int]:
    is_prime = [True] * (limit + 1)
    is_prime[0] = is_prime[1] = False
    for n in range(2, int(limit**0.5) + 1):
        if is_prime[n]:
            for k in range(n * n, limit + 1, n):
                is_prime[k] = False
    return [n for n in range(limit + 1) if is_prime[n]]


primes = sieve(100)
print(primes)
print(len(primes), "primes below 100, the largest is", max(primes))

twins = [(p, q) for p, q in zip(primes, primes[1:]) if q - p == 2]
print(twins)
