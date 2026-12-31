FROM pytorch/pytorch:2.8.0-cuda12.8-cudnn9-runtime

WORKDIR /knyholos

# Install system dependencies for audio processing
RUN apt-get update && \
    apt-get install -y --no-install-recommends ffmpeg libsndfile1 && \
    rm -rf /var/lib/apt/lists/*

# Install Python dependencies
COPY app/requirements.txt /knyholos/app/requirements.txt
RUN pip install --no-cache-dir -r app/requirements.txt && \
    pip install --no-cache-dir qwen-tts==0.1.1

# Copy application code
COPY app/ /knyholos/app/
COPY prompts/ /knyholos/prompts/
COPY builtin_lora/ /knyholos/builtin_lora/

# Create directories for runtime data
RUN mkdir -p /knyholos/projects \
    /knyholos/exports \
    /knyholos/designed_voices \
    /knyholos/clone_voices \
    /knyholos/lora_models \
    /knyholos/lora_datasets \
    /knyholos/dataset_builder \
    /knyholos/uploads

# Bind to 0.0.0.0 inside the container
ENV KNYHOLOS_HOST=0.0.0.0
EXPOSE 4200

CMD ["python", "app/app.py"]
