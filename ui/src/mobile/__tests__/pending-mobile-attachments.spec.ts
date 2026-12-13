import { beforeEach, describe, expect, it } from 'vitest'

import {
  clearMobileAttachments,
  stageMobileAttachments,
  takeMobileAttachments,
} from '../pending-mobile-attachments'

describe('pending-mobile-attachments', () => {
  beforeEach(() => {
    clearMobileAttachments()
  })

  it('stages a snapshot and consumes it exactly once', () => {
    const images = ['https://cdn/a.png']
    const names = ['a.pdf']
    stageMobileAttachments({
      imageUrls: images,
      documentKeys: ['upload/a.pdf'],
      documentNames: names,
    })
    images.push('https://cdn/late.png')
    names.push('late.pdf')

    const taken = takeMobileAttachments()
    expect(taken).toEqual({
      imageUrls: ['https://cdn/a.png'],
      audioUrls: [],
      videoUrls: [],
      documentKeys: ['upload/a.pdf'],
      documentNames: ['a.pdf'],
    })
    expect(takeMobileAttachments()).toBeNull()
  })

  it('clears the slot when staging an empty attachment set', () => {
    stageMobileAttachments({ imageUrls: ['https://cdn/a.png'] })
    stageMobileAttachments({ imageUrls: [] })

    expect(takeMobileAttachments()).toBeNull()
  })
})
