PYTHON ?= python3
export ANSIBLE_HOME := $(CURDIR)/.ansible

.PHONY: syntax test demo
syntax:
	ansible-playbook -i inventory/example.yml deploy.yml --syntax-check

test: syntax demo

demo:
	$(PYTHON) tests/drill.py
