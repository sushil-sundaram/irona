# KiCad 9 (the version PCBWorld's engine is built on) with the Java that Freerouting 2.1.0 needs.
FROM eclipse-temurin:21-jre AS java
FROM kicad/kicad:9.0
COPY --from=java /opt/java/openjdk /opt/java
ENV PATH="/opt/java/bin:${PATH}"
