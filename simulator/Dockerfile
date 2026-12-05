FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
COPY configs ./configs
RUN pip install --no-cache-dir ".[mqtt]"
ENV STEELSIM_CONFIG_DIR=/app/configs
ENTRYPOINT ["steelsim"]
CMD ["run", "--scenario", "normal_day", "--speed", "60", "--out", "mqtt://mosquitto:1883", "--mqtt-commands", "mqtt://mosquitto:1883"]
