// The wfi is the last instruction of a 16-byte line.
.balign 16
.global main
.type main, @function
main:
    nop
    nop
    nop
    wfi
.global after_wfi
after_wfi:
    ret

// Here it is the first instruction of a line and starts after about 100 cycles.
.balign 16
.global delayed_wfi
delayed_wfi:
    li a0, 50
1:
    addi a0, a0, -1
    bnez a0, 1b
    nop
    wfi
.global after_delayed_wfi
after_delayed_wfi:
    ret
