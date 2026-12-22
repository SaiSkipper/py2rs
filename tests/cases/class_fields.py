"""Dataclasses holding sets, plain objects and text that is not ASCII."""

from dataclasses import dataclass


class Engine:
    def __init__(self, power: int) -> None:
        self.power = power


@dataclass
class Car:
    engine: Engine
    seats: set[int]


@dataclass
class Label:
    text: str
    parts: list[str]


@dataclass
class Shelf:
    label: Label
    size: tuple[int, float]


car = Car(Engine(90), {1, 2})
cars = [car]
cars[0].seats.add(3)
print(len(car.seats), cars[0].engine.power, car == cars[0], Car(car.engine, {1}) == car)
label = Label("\u200b caf\u00e9 \U0001f600 'q'", ["\u0645", "\n"])
print(label)
print(Shelf(label, (1, 2.0)), [label])
