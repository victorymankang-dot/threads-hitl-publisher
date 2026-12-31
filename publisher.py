"""발행처. 결과가 바깥으로 나가는 유일한 곳이다.

발행처는 name, effect(posts, comment), publish(key, posts, comment)만 있으면 된다.
같은 key로 두 번 불려도 한 번만 나가게 만드는 것은 발행처의 책임이다.
"""
from typing import Optional

POST_LIMIT = 500   # Threads 글 하나의 한도


def threads_length(text: str) -> int:
    """Threads는 이모지를 UTF-8 바이트 수로 센다."""
    return sum(len(c.encode()) if ord(c) >= 0x1F000 or 0x2600 <= ord(c) <= 0x27BF else 1 for c in text)


class MockThreads:
    """모의 발행. 외부로 요청을 보내지 않고 영수증만 돌려준다. 기록은 체크포인트에 남는다."""
    name = "모의 Threads 계정"

    def effect(self, posts: list[str], comment: Optional[str]) -> str:
        what = f"글 {len(posts)}개" + ("와 첫 댓글 1개" if comment else "")
        return f"{what}가 {self.name}에 공개됩니다. 지워도 이미 읽히거나 캡처된 것은 되돌릴 수 없습니다."

    def publish(self, key: str, posts: list[str], comment: Optional[str]) -> dict:
        return {"channel": self.name, "post_id": f"mock-{key}"}   # key로 만들어 두 번 불려도 같은 글이다
