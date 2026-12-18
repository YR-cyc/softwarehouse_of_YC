"""Deterministic mutation fuzzing for public input validators."""

import random
import string
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from code.errors import ValidationError
from code.validation import money_to_cents, parse_datetime, positive_integer


SEED = 20261206
ITERATIONS = 2000


def main() -> None:
    generator = random.Random(SEED)
    alphabet = string.printable + "中文\x00"
    validators = (positive_integer, money_to_cents, parse_datetime)

    for iteration in range(ITERATIONS):
        value = "".join(
            generator.choice(alphabet)
            for _ in range(generator.randrange(0, 65))
        )
        for validator in validators:
            try:
                validator(value, "模糊测试输入")
            except ValidationError:
                continue
            except Exception:
                print(
                    f"Crash: seed={SEED}, iteration={iteration}, "
                    f"validator={validator.__name__}, input={value!r}"
                )
                raise

    print(
        f"Fuzz completed: seed={SEED}, inputs={ITERATIONS}, "
        f"validator executions={ITERATIONS * len(validators)}, crashes=0"
    )


if __name__ == "__main__":
    main()
