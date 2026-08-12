# 零三方依赖：仅用 Python 标准库，镜像只需基础运行时。
# 多阶段并非必需，但保留清晰分层以便后续接入依赖扫描。
FROM python:3.13-slim AS runtime

# 生产实践：非 root 运行
RUN groupadd --system app && useradd --system --gid app --home /app app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    APP_ENV=prod

WORKDIR /app

# 仅复制运行所需文件（app 包 + 入口）；配置全部走环境变量/Secret
COPY --chown=app:app app ./app
COPY --chown=app:app run.py ./run.py

USER app

# 编排看板 5000；三系统 5101/5102/5103
EXPOSE 5000 5101 5102 5103

# 角色由容器命令决定：docker-compose / K8s 通过 command 覆盖
ENTRYPOINT ["python", "run.py"]
CMD ["--role", "all"]
