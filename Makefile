PYTHON ?= python
CONFIG ?= baseline
CONCURRENCY ?= 1
TASKS := setup env models up health seed test eval dev load demo down
.PHONY: $(TASKS)
$(TASKS):
	$(PYTHON) run.py $@ --config $(CONFIG) --concurrency $(CONCURRENCY) $(OPTIONS)
