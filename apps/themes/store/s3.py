import boto3
from botocore.exceptions import ClientError

from apps.themes.errors import ThemeUnavailable, VersionExists, VersionNotFound
from apps.themes.manifest import VERSION_RE, check_name_version, semver_key
from apps.themes.store import PACKAGE, SIGNATURE

NOT_FOUND = ('404', 'NoSuchKey', 'NotFound')


class S3Store:
    """Any S3-compatible service. Credentials come from boto3's default chain (environment, instance role, IRSA),
    never from the store URL. The signature is written last, so a version counts as published only when complete."""

    def __init__(self, bucket, prefix='', endpoint_url=None):
        self.bucket = bucket
        self.prefix = prefix.strip('/')
        self.client = boto3.client('s3', endpoint_url=endpoint_url)

    def _key(self, name, version, filename):
        check_name_version(name, version)
        return '/'.join(part for part in (self.prefix, name, version, filename) if part)

    def put(self, name, version, package, signature):
        if self.exists(name, version):
            raise VersionExists(f'{name}@{version} is already published.')
        try:
            self.client.put_object(Bucket=self.bucket, Key=self._key(name, version, PACKAGE), Body=package,
                                   ContentType='application/zip')
            self.client.put_object(Bucket=self.bucket, Key=self._key(name, version, SIGNATURE), Body=signature,
                                   ContentType='application/json', IfNoneMatch='*')
        except ClientError as error:
            if error.response.get('Error', {}).get('Code') in ('PreconditionFailed', '412'):
                raise VersionExists(f'{name}@{version} is already published.')
            raise ThemeUnavailable(f'Could not publish {name}@{version} to the theme store.') from error

    def get(self, name, version):
        try:
            signature = self.client.get_object(Bucket=self.bucket, Key=self._key(name, version, SIGNATURE))
            package = self.client.get_object(Bucket=self.bucket, Key=self._key(name, version, PACKAGE))
            return package['Body'].read(), signature['Body'].read()
        except ClientError as error:
            if error.response.get('Error', {}).get('Code') in NOT_FOUND:
                raise VersionNotFound(f'{name}@{version} is not in the theme store.')
            raise ThemeUnavailable(f'Could not read {name}@{version} from the theme store.') from error

    def delete(self, name, version):
        """Remove a version (signature first, so it stops counting as published). Only for an orphan that no
        ThemeVersion row refers to: a failed store upload. Missing is not an error (S3 deletes are idempotent)."""
        try:
            for filename in (SIGNATURE, PACKAGE):
                self.client.delete_object(Bucket=self.bucket, Key=self._key(name, version, filename))
        except ClientError as error:
            raise ThemeUnavailable(f'Could not delete {name}@{version} from the theme store.') from error

    def exists(self, name, version):
        try:
            self.client.head_object(Bucket=self.bucket, Key=self._key(name, version, SIGNATURE))
            return True
        except ClientError as error:
            if error.response.get('Error', {}).get('Code') in NOT_FOUND:
                return False
            raise ThemeUnavailable('Could not reach the theme store.') from error

    def versions(self, name):
        check_name_version(name, '0.0.0')
        prefix = '/'.join(part for part in (self.prefix, name) if part) + '/'
        found = set()
        paginator = self.client.get_paginator('list_objects_v2')
        for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
            for item in page.get('Contents', []):
                rest = item['Key'][len(prefix):].split('/')
                if len(rest) == 2 and rest[1] == SIGNATURE and VERSION_RE.match(rest[0]):
                    found.add(rest[0])
        return sorted(found, key=semver_key)
