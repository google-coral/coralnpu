"""Runs a kernel test ELF, its runfiles path in CORALFLOW_ELF, and prints its log"""

import os

from coralnpu_test_utils.coralflow.runner import coralflow_main, coralflow_test

# CRT value of _ret until main returns
CRT_RUNNING = 0x0BADD00D


@coralflow_test(highmem=True)
async def kernel_test(fixture):
    await fixture.load_elf_and_lookup_symbols(
        os.environ["CORALFLOW_ELF"], ["test_log", "_ret"]
    )
    try:
        await fixture.run_to_halt(timeout_cycles=1_000_000_000)
    finally:
        log = (await fixture.read("test_log")).tobytes()
        print(log.split(b"\0", 1)[0].decode(), end="")
    failures = await fixture.read_word("_ret")
    assert failures != CRT_RUNNING, "main trapped or never returned"
    assert failures == 0, f"{failures} failing cases"


if __name__ == "__main__":
    coralflow_main()
