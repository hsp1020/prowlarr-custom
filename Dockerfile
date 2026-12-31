FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates tzdata libicu72 libssl3 libsqlite3-0 libgssapi-krb5-2 libstdc++6 zlib1g && rm -rf /var/lib/apt/lists/* \
 && groupadd --gid 1001 prowlarr && useradd --uid 1001 --gid 1001 --home-dir /config --no-create-home prowlarr \
 && install -d -o 1001 -g 1001 /config
COPY dist/Prowlarr/ /opt/Prowlarr/
ENV TZ=Asia/Seoul HOME=/config DOTNET_EnableDiagnostics=0
USER 1001:1001
EXPOSE 9696
VOLUME ["/config"]
ENTRYPOINT ["/opt/Prowlarr/Prowlarr","-nobrowser","-data=/config"]
