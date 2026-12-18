FROM python:3.12-slim-trixie

# ffmpeg for audio/video, clang + lld for building iPhone .dylib files, git to fetch the iOS SDK
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg ca-certificates clang lld git \
    && rm -rf /var/lib/apt/lists/*

# iOS SDK (headers + library stubs) for compiling arm64 iPhone code on Linux, from github.com/theos/sdks
RUN git clone --depth 1 --filter=blob:none --sparse https://github.com/theos/sdks /tmp/sdks \
    && cd /tmp/sdks && git sparse-checkout set iPhoneOS16.5.sdk \
    && mkdir -p /opt/ios-sdk && mv iPhoneOS16.5.sdk /opt/ios-sdk/ \
    && rm -rf /tmp/sdks && chmod -R a+rX /opt/ios-sdk

# Uploaded code is compiled as this unprivileged user, so it can't read the server's secrets
RUN useradd --system --no-create-home --shell /usr/sbin/nologin builder

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -U -r requirements.txt gunicorn
COPY app.py .
ENV HOST=0.0.0.0 PORT=8000 IOS_SDK=/opt/ios-sdk/iPhoneOS16.5.sdk
EXPOSE 8000
# One worker keeps the in-memory job list consistent; threads handle parallel requests.
CMD gunicorn --workers 1 --threads 8 --timeout 900 --bind 0.0.0.0:${PORT} app:app
