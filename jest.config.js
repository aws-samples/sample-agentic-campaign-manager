module.exports = {
  testEnvironment: 'node',
  roots: ['<rootDir>/legacy/test'],
  testMatch: ['**/*.test.ts'],
  transform: {
    '^.+\\.tsx?$': 'ts-jest'
  }
};