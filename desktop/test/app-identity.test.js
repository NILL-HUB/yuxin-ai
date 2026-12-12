'use strict'

const { test } = require('node:test')
const assert = require('node:assert/strict')

const {
  resolveAppIdentity,
  DEV_APP_ID,
  PROD_APP_ID,
  DEV_DISPLAY_NAME,
  PROD_DISPLAY_NAME,
  DEV_USER_DATA_DIR,
  PROD_USER_DATA_DIR,
} = require('../app-identity')

test('packaged production build uses production identity', () => {
  const identity = resolveAppIdentity({
    appName: 'yujianwo-desktop',
    exeName: '钰见我.exe',
    packaged: true,
  })
  assert.deepEqual(identity, {
    isDev: false,
    displayName: PROD_DISPLAY_NAME,
    aumid: PROD_APP_ID,
    userDataDirName: PROD_USER_DATA_DIR,
  })
})

test('packaged dev build uses dev identity and keeps its userData dir', () => {
  const identity = resolveAppIdentity({
    appName: 'yujianwo-desktop-dev',
    exeName: '钰见我 Dev.exe',
    packaged: true,
  })
  assert.deepEqual(identity, {
    isDev: true,
    displayName: DEV_DISPLAY_NAME,
    aumid: DEV_APP_ID,
    userDataDirName: DEV_USER_DATA_DIR,
  })
})

test('dev exe name wins even if package name is production', () => {
  const identity = resolveAppIdentity({
    appName: 'yujianwo-desktop',
    exeName: '钰见我 Dev.exe',
    packaged: true,
  })
  assert.equal(identity.isDev, true)
  assert.equal(identity.aumid, DEV_APP_ID)
})

test('unpackaged electron runs as dev', () => {
  const identity = resolveAppIdentity({
    appName: 'yujianwo-desktop',
    exeName: 'electron.exe',
    packaged: false,
  })
  assert.equal(identity.isDev, true)
  assert.equal(identity.aumid, DEV_APP_ID)
})
