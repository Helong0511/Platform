-- Publisher CPS 下游认证凭据引用与参数模板版本；不存储凭据明文。
ALTER TABLE publishers
    ADD COLUMN postback_auth_credential_ref VARCHAR(128) NULL COMMENT 'Postback 认证凭据引用',
    ADD COLUMN postback_auth_credential_version VARCHAR(64) NULL COMMENT 'Postback 认证凭据版本',
    ADD COLUMN postback_parameter_template_version VARCHAR(64) NOT NULL DEFAULT 'publisher-postback-v1' COMMENT 'Postback 参数模板版本';
