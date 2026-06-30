import * as cdk from 'aws-cdk-lib';
import * as cognito from 'aws-cdk-lib/aws-cognito';
import { Construct } from 'constructs';
import { AuthConstructProps, AuthResources } from './types';

/**
 * AuthConstruct provisions a Cognito User Pool with a PKCE-enabled SPA client
 * and a Hosted UI domain. The user pool's issuer URL is consumed by
 * AgentCoreConstruct's customJwtAuthorizer; the SPA client id is used by the
 * Vite frontend's oidc-client-ts auth flow.
 *
 * No M2M client. Browser holds the access token after PKCE exchange and calls
 * AgentCore Runtime directly — no server-side proxy holds a client secret.
 */
export class AuthConstruct extends Construct implements AuthResources {
  public readonly userPool: cognito.UserPool;
  public readonly userPoolDomain: cognito.UserPoolDomain;
  public readonly spaClient: cognito.UserPoolClient;
  public readonly cognitoDomainUrl: string;
  public readonly issuerUrl: string;
  public readonly discoveryUrl: string;

  constructor(scope: Construct, id: string, props: AuthConstructProps) {
    super(scope, id);

    const stackName = cdk.Stack.of(this).stackName;
    const account = cdk.Stack.of(this).account;
    const region = props.region;

    this.userPool = new cognito.UserPool(this, 'UserPool', {
      userPoolName: `email-marketing-${props.stage}`,
      selfSignUpEnabled: false,
      signInAliases: { email: true },
      autoVerify: { email: true },
      passwordPolicy: {
        minLength: 12,
        requireLowercase: true,
        requireUppercase: true,
        requireDigits: true,
        requireSymbols: true,
      },
      removalPolicy: props.stage === 'prod'
        ? cdk.RemovalPolicy.RETAIN
        : cdk.RemovalPolicy.DESTROY,
    });

    // Hosted UI domain. Cognito domain prefixes are globally unique per
    // region; suffix with the first 6 digits of the account id so two
    // accounts in the same region don't collide.
    if (cdk.Token.isUnresolved(account)) {
      throw new Error('AuthConstruct requires an explicit account in env (got unresolved token).');
    }
    const domainPrefix = `email-mkt-${props.stage}-${account.slice(0, 6)}`;
    this.userPoolDomain = this.userPool.addDomain('Domain', {
      cognitoDomain: { domainPrefix },
    });

    // SPA client — PKCE only, no secret in the browser.
    this.spaClient = this.userPool.addClient('SpaClient', {
      userPoolClientName: `email-marketing-${props.stage}-spa`,
      generateSecret: false,
      authFlows: { userSrp: true },
      oAuth: {
        flows: { authorizationCodeGrant: true },
        callbackUrls: props.callbackUrls,
        logoutUrls: props.logoutUrls,
        scopes: [
          cognito.OAuthScope.OPENID,
          cognito.OAuthScope.EMAIL,
          cognito.OAuthScope.PROFILE,
        ],
      },
      supportedIdentityProviders: [
        cognito.UserPoolClientIdentityProvider.COGNITO,
      ],
      preventUserExistenceErrors: true,
      enableTokenRevocation: true,
      accessTokenValidity: cdk.Duration.hours(1),
      idTokenValidity: cdk.Duration.hours(1),
      refreshTokenValidity: cdk.Duration.days(30),
    });

    this.cognitoDomainUrl = `https://${domainPrefix}.auth.${region}.amazoncognito.com`;
    this.issuerUrl = `https://cognito-idp.${region}.amazonaws.com/${this.userPool.userPoolId}`;
    this.discoveryUrl = `${this.issuerUrl}/.well-known/openid-configuration`;

    new cdk.CfnOutput(this, 'UserPoolId', {
      value: this.userPool.userPoolId,
      description: 'Cognito User Pool ID',
      exportName: `${stackName}-UserPoolId`,
    });

    new cdk.CfnOutput(this, 'UserPoolClientId', {
      value: this.spaClient.userPoolClientId,
      description: 'Cognito SPA client ID (PKCE, no secret)',
      exportName: `${stackName}-UserPoolClientId`,
    });

    new cdk.CfnOutput(this, 'UserPoolDomain', {
      value: this.cognitoDomainUrl,
      description: 'Cognito Hosted UI domain (full URL)',
      exportName: `${stackName}-UserPoolDomain`,
    });

    new cdk.CfnOutput(this, 'CognitoIssuerUrl', {
      value: this.issuerUrl,
      description: 'Cognito issuer URL (used by AgentCore customJwtAuthorizer)',
      exportName: `${stackName}-CognitoIssuerUrl`,
    });
  }
}
