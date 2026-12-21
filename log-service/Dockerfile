# The log service as one container image (used by deploy/docker-compose.prod.yml).
#   docker build -t nigrani-log-service .
FROM maven:3.9-eclipse-temurin-21 AS build
WORKDIR /src
COPY pom.xml .
RUN mvn -q -B dependency:go-offline
COPY src ./src
RUN mvn -q -B -DskipTests package

FROM eclipse-temurin:21-jre
RUN useradd --system --uid 10001 --home /app nigrani && mkdir -p /app/data/archive /app/config /app/secrets && chown -R nigrani /app
WORKDIR /app
COPY --from=build /src/target/log-service.jar /app/log-service.jar
USER nigrani
EXPOSE 8095
ENV JAVA_TOOL_OPTIONS="-XX:MaxRAMPercentage=70 -XX:+ExitOnOutOfMemoryError"
HEALTHCHECK --interval=15s --timeout=5s --start-period=60s --retries=5 \
  CMD curl -fsS http://127.0.0.1:8095/health > /dev/null || exit 1
ENTRYPOINT ["java", "-jar", "/app/log-service.jar"]
CMD ["all"]
