# 常用运维 / 开发命令。零三方依赖，仅需 Python 3.10+。

PY ?= python

.PHONY: help run migrate check-db seed test compile config clean

help:
	@echo "可用目标："
	@echo "  run       启动全部组件（python run.py --role all）"
	@echo "  migrate   执行数据库迁移（幂等）"
	@echo "  check-db  校验迁移状态"
	@echo "  seed      为空表灌入演示主数据"
	@echo "  test      运行测试套件"
	@echo "  compile   语法编译检查（compileall）"
	@echo "  config    打印生效配置"

run:
	$(PY) run.py

migrate:
	$(PY) -m app.cli migrate

check-db:
	$(PY) -m app.cli check-db

seed:
	$(PY) -m app.cli seed

test:
	$(PY) -m pytest -q tests/

compile:
	$(PY) -m compileall -q app agents systems run.py api.py

config:
	$(PY) run.py --print-config

clean:
	$(PY) -c "import shutil, glob; [shutil.rmtree(p, ignore_errors=True) for p in glob.glob('data_run*')]"
