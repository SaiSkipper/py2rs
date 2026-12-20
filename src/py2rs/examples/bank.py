from dataclasses import dataclass


@dataclass
class Account:
    owner: str
    balance: float

    def deposit(self, amount: float) -> None:
        self.balance += amount

    def withdraw(self, amount: float) -> bool:
        if amount > self.balance:
            return False
        self.balance -= amount
        return True


accounts = [Account("Lina", 120.0), Account("Omar", 35.5)]
accounts[0].deposit(30.25)
print(accounts[1].withdraw(50.0), accounts[1].withdraw(20.0))

total = sum(acc.balance for acc in accounts)
for acc in accounts:
    print(f"{acc.owner:>5}: {acc.balance:8.2f}")
print(f"total: {total:.2f}")
print(accounts[0])
