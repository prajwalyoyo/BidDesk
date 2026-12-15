FROM public.ecr.aws/lambda/python:3.12
COPY functions/worker.py layer/python/domain.py ${LAMBDA_TASK_ROOT}/
CMD ["worker.publish"]
