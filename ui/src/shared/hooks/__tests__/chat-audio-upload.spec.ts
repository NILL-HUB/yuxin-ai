import { ref } from 'vue'
import { describe, expect, it, vi } from 'vitest'
import {
  CHAT_AUDIO_UPLOAD_LIMIT,
  useChatAudioUpload,
  validateAudioFile,
} from '@/shared/hooks/use-chat-audio-upload'

const makeFile = (name: string, type: string, size = 1024): File => {
  const file = new File(['x'], name, { type })
  Object.defineProperty(file, 'size', { value: size })
  return file
}

describe('useChatAudioUpload', () => {
  it('validates audio type and size', () => {
    expect(validateAudioFile(makeFile('a.mp3', 'audio/mpeg'))).toBe('')
    expect(validateAudioFile(makeFile('a.txt', 'text/plain'))).toContain('仅支持音频文件')
    expect(
      validateAudioFile(makeFile('big.wav', 'audio/wav', 21 * 1024 * 1024)),
    ).toContain('20MB')
  })

  it('blocks when audio limit reached', () => {
    const onError = vi.fn()
    const click = vi.fn()
    const audioUrls = ref(Array.from({ length: CHAT_AUDIO_UPLOAD_LIMIT }, (_, i) => `u-${i}`))
    const { triggerAudioInput } = useChatAudioUpload({
      audioUrls,
      uploadFileLoading: ref(false),
      fileInput: ref({ click } as unknown as HTMLInputElement),
      uploadAudio: vi.fn(),
      onError,
      onSuccess: vi.fn(),
    })

    expect(triggerAudioInput()).toBe(false)
    expect(onError).toHaveBeenCalled()
    expect(click).not.toHaveBeenCalled()
  })

  it('uploads selected file and appends audio url', async () => {
    const onError = vi.fn()
    const onSuccess = vi.fn()
    const uploadAudio = vi.fn().mockResolvedValue({
      data: { audio_url: 'https://example.com/a.mp3' },
    })
    const audioUrls = ref<string[]>([])
    const { handleAudioFileChange } = useChatAudioUpload({
      audioUrls,
      uploadFileLoading: ref(false),
      fileInput: ref(null),
      uploadAudio,
      onError,
      onSuccess,
    })

    const file = makeFile('a.mp3', 'audio/mpeg')
    const input = { files: [file], value: 'a.mp3' } as unknown as HTMLInputElement
    await handleAudioFileChange({ target: input } as unknown as Event)

    expect(uploadAudio).toHaveBeenCalledWith(file)
    expect(audioUrls.value).toEqual(['https://example.com/a.mp3'])
    expect(onSuccess).toHaveBeenCalled()
    expect(onError).not.toHaveBeenCalled()
    // 允许同一文件再次选择
    expect(input.value).toBe('')
  })
})
