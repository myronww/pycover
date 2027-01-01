
RM := rm -rf
PYTHON ?= python3
GENINFO ?= geninfo
GENHTML ?= genhtml

# Add inputs and outputs from these tool invocations to the build variables 
C_SRCS += branch_counts.c 

OBJS += branch_counts.o 

C_DEPS += branch_counts.d 

ifneq ($(MAKECMDGOALS),clean)
ifneq ($(strip $(C_DEPS)),)
-include $(C_DEPS)
endif
endif

-include ../makefile.defs

# Add inputs and outputs from these tool invocations to the build variables 

# All Target
all: branch_counts.info

# The html_ref directory contains committed reference output, so new reports are written to html_out
html_out: branch_counts_ref.info
	$(GENHTML) -o html_out ./branch_counts_ref.info

# Reference trace file, generated with the lcov tools
branch_counts_ref.info: branch_counts.gcda
	$(GENINFO) . -o branch_counts_ref.info

# Trace file generated with pycover
branch_counts.info: branch_counts.gcda ../pycover.py
	$(PYTHON) ../pycover.py --quiet --capture --data-path . --output-file branch_counts.info

branch_counts.gcda: branch_counts
	$(RM) branch_counts.gcda
	./branch_counts

test:
	$(PYTHON) -m unittest -v test_pycover

# Tool invocations
branch_counts: $(OBJS) $(USER_OBJS)
	@echo 'Building target: $@'
	@echo 'Invoking: GCC C Linker'
	gcc -ftest-coverage -fprofile-arcs -o "branch_counts" $(OBJS) $(USER_OBJS) $(LIBS)
	@echo 'Finished building target: $@'
	@echo ' '

# Each subdirectory must supply rules for building sources it contributes
%.o: %.c
	@echo 'Building file: $<'
	@echo 'Invoking: GCC C Compiler'
	gcc -O0 -g3 -Wall -c -fmessage-length=0 -ftest-coverage -fprofile-arcs -MMD -MP -MF"$(@:%.o=%.d)" -MT"$(@:%.o=%.d)" -o "$@" "$<"
	@echo 'Finished building: $<'
	@echo ' '

# Other Targets
clean:
	-$(RM) $(OBJS) $(C_DEPS) branch_counts *.gcno *.gcda *.info html_out
	-@echo ' '

.PHONY: all clean test
.SECONDARY:

-include ../makefile.targets
