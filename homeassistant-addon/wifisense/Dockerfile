ARG BUILD_FROM
FROM ${BUILD_FROM}

RUN apk add --no-cache nginx

# Supervisor builds with this directory as its context. Fetch the server at the
# revision shipped with this add-on version.
ARG WIFISENSE_REF=2ddf75e93b093a6814603f457fe2c2df58d985aa
ADD https://codeload.github.com/gwiersma/wifi-sensing/tar.gz/${WIFISENSE_REF} /tmp/wifisense.tar.gz
RUN mkdir /tmp/wifisense \
    && tar -xzf /tmp/wifisense.tar.gz -C /tmp/wifisense --strip-components=1 \
        "wifi-sensing-${WIFISENSE_REF}/server" \
    && python3 -m pip install --no-cache-dir /tmp/wifisense/server \
    && rm -rf /tmp/wifisense /tmp/wifisense.tar.gz

COPY nginx.conf /etc/nginx/wifisense.conf
COPY run.sh /run.sh
RUN chmod 0755 /run.sh

ENV PYTHONUNBUFFERED=1
EXPOSE 5566/udp 8099
CMD ["/run.sh"]
